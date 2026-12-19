# orders/paypal.py
from django.http import JsonResponse
from django.db import transaction
import requests
import base64
import json
from django.http import HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST
from django.conf import settings
from decimal import Decimal, ROUND_HALF_UP
from accounts.data import INTEGER_CURRENCIES, CURRENCY_SYMBOL
from store.models import ProductVariation
from .tasks import send_order_confirmation_email_task, send_gift_voucher_email_task, send_e_product_email_task
from django.db import models 
from accounts.models import CustomerVoucher
from django.utils import timezone
from carts.models import CheckoutInfo
from django.core.exceptions import ValidationError

# Modern paypalserversdk v6 bindings
from paypalserversdk.paypal_serversdk_client import PaypalServersdkClient
from paypalserversdk.configuration import Environment
from paypalserversdk.http.auth.o_auth_2 import ClientCredentialsAuthCredentials
from paypalserversdk.logging.configuration.api_logging_configuration import LoggingConfiguration, RequestLoggingConfiguration
from paypalserversdk.models.order_request import OrderRequest
from paypalserversdk.models.checkout_payment_intent import CheckoutPaymentIntent
from paypalserversdk.models.purchase_unit_request import PurchaseUnitRequest
from paypalserversdk.models.amount_with_breakdown import AmountWithBreakdown
from paypalserversdk.models.amount_breakdown import AmountBreakdown
from paypalserversdk.models.order_application_context import OrderApplicationContext
from paypalserversdk.models.order_application_context_user_action import OrderApplicationContextUserAction
from paypalserversdk.api_helper import APIHelper
from paypalserversdk.models.money import Money

from carts.models import ProformaInvoice, CartItem
from .models import Order, Payment, OrderProduct, OrderVoucherUsage
from store.models import DigitalDownloadToken
from .utils import (
    get_paypal_items, fmt, mark_off_perk_at_checkout, 
    execute_atomic_voucher_deduction, VoucherBalanceError, _record_voucher_ledger,
    VoucherDriftError, assert_session_voucher_drift_free
)

import json
import logging
from datetime import timedelta
from .views import _record_voucher_ledger

logger = logging.getLogger(__name__)

CLIENT_ID = settings.PAYPAL_CLIENT_ID
CLIENT_SECRET = settings.PAYPAL_SECRET
PAYPAL_MODE = settings.PAYPAL_MODE

# Dynamic environment routing configuration
paypal_env = Environment.LIVE if PAYPAL_MODE == 'live' else Environment.SANDBOX

client = PaypalServersdkClient(
    client_credentials_auth_credentials = ClientCredentialsAuthCredentials(
        o_auth_client_id = CLIENT_ID,
        o_auth_client_secret = CLIENT_SECRET
    ),
    environment=paypal_env,
    logging_configuration=LoggingConfiguration(
        log_level=10, # DEBUG
        request_logging_config=RequestLoggingConfiguration(log_body=True)
    )
)

def get_paypal_client_token(request):
    """Generates a short-lived client token authorizing front-end checkout button bindings."""
    # 🎯 FIX: Direct the engine to the official API endpoints instead of the standard landing domain
    if PAYPAL_MODE == 'live':
        url = "https://api-m.paypal.com/v1/oauth2/token"
    else:
        url = "https://api-m.sandbox.paypal.com/v1/oauth2/token"

    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "Accept-Language": "en_US",
    }
    
    payload = {
        "grant_type": "client_credentials", 
        "response_type": "client_token"
    }

    try:
        # Use Basic Authentication (Client ID & Client Secret) automatically encoded by requests
        response = requests.post(url, auth=(CLIENT_ID, CLIENT_SECRET), headers=headers, data=payload)
        
        # This will catch bad request statuses (400, 401, 500) before trying to decode JSON
        response.raise_for_status()
        
        return JsonResponse(response.json())
        
    except requests.exceptions.HTTPError as http_err:
        # Capture raw text if PayPal responds with API validation error strings
        print(f"PayPal HTTP Error: {http_err} | Response Content: {response.text}")
        return JsonResponse({"error": "PayPal authentication rejected.", "details": response.text}, status=response.status_code)
        
    except requests.exceptions.RequestException as e:
        print("PayPal Connection Error: ", e)
        return JsonResponse({"error": "Network connection error.", "details": str(e)}, status=500)


@require_POST
def create_paypal_order(request):
    """
    Builds the structural transaction request envelope. Absorbs integer 
    rounding variances surgically using PayPal's native handling fee block.
    """
    proforma_invoice_number = request.GET.get("invoice")

    try:
        # L1: Lock stock AND finalize the cart inside the same atomic
        # block. This is the 31:00 stock-lock from the 2026-12-12
        # design: once the customer clicks PayPal, the items are
        # held for them until capture succeeds or abandon_paypal_order
        # restores them. The finalized_at stamp on the cart prevents
        # any other session from checking out the same cart while
        # this PayPal is in flight.
        with transaction.atomic():
            invoice = ProformaInvoice.objects.select_for_update().get(
                proforma_order_number=proforma_invoice_number,
                is_ordered=False
            )
            cart_items = CartItem.objects.filter(cart=invoice.cart, is_active=True)

            # 🎯 ATOMIC SOURCE STOCK CHECK + DEDUCT
            for item in cart_items:
                variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)

                if variation.stock < item.quantity:
                    return JsonResponse({
                        "error_code": "OUT_OF_STOCK",
                        "title": "庫存不足｜Out of Stock Alert",
                        "text": f"抱歉，商品 [{variation}] 僅剩 {variation.stock} 件可用庫存，無法完成鎖定。<br>Sorry, [{variation}] only has {variation.stock} units remaining.",
                        "redirect_url": "/carts/cart/"
                    }, status=400)

                # Lock the stock now. capture_paypal_order will NOT
                # re-deduct (it deducts only if the row still shows
                # the pre-deduct value — see the capture-side guard
                # below). abandon_paypal_order restores it.
                if not variation.is_instant_eproduct:
                    variation.stock -= item.quantity
                    variation.save(update_fields=['stock'])

            # Stamp the cart as finalized-by-this-session. Any other
            # session landing on this cart will be bounced by the
            # cart()/checkout()/place_order() finalized checks.
            if invoice.cart is not None:
                invoice.cart.finalized_at = timezone.now()
                invoice.cart.finalized_by_session = (
                    request.session.session_key or ""
                )
                invoice.cart.save(update_fields=[
                    'finalized_at', 'finalized_by_session',
                ])

        user = request.user if request.user.is_authenticated else None
        foreign_currency_code = request.GET.get("foreign_currency_code", "HKD").upper().strip()
        locked_rate = request.GET.get("locked_rate")

        proforma_order = ProformaInvoice.objects.get(proforma_order_number=proforma_invoice_number, is_ordered=False)
        cart_items = CartItem.objects.filter(cart=proforma_order.cart)
        order = Order.objects.filter(order_number=proforma_invoice_number, is_ordered=False).first()
        
        is_int = foreign_currency_code in INTEGER_CURRENCIES
        exponent = Decimal('1') if is_int else Decimal('0.01')

        # 1. Fetch line items and extract precise decimal difference metrics
        items_breakdown = get_paypal_items(cart_items, foreign_currency_code, locked_rate, proforma_order.cart_total_foreign)
        items = items_breakdown["items_list"]
        rounding_variance = items_breakdown["rounding_adjustment"]  

        # 2. Map financial components safely using true numeric Decimals
        item_total = items_breakdown["amount_total_foreign"]
        shipping_cost = Decimal(str(proforma_order.shipping_cost_amount_foreign)).quantize(exponent, rounding=ROUND_HALF_UP)
        tax_total = Decimal(str(proforma_order.tax_amount_foreign)).quantize(exponent, rounding=ROUND_HALF_UP)
        
        d_foreign = Decimal(str(proforma_order.discount_amount_foreign))
        v_foreign = Decimal(str(proforma_order.applied_voucher_amount_foreign))
        discount_total = (d_foreign + v_foreign).quantize(exponent, rounding=ROUND_HALF_UP)

        # 3. ABSORB DEVIATIONS SURGICALLY (Never pass a negative value to PayPal)
        handling_cost = Decimal('0.00')

        if rounding_variance > Decimal('0.00'):
            # Positives increase the total; allocate safely to handling
            handling_cost = rounding_variance.quantize(exponent, rounding=ROUND_HALF_UP)
        elif rounding_variance < Decimal('0.00'):
            # Negatives decrease the total; add the positive absolute amount into the discount pile
            discount_total += abs(rounding_variance).quantize(exponent, rounding=ROUND_HALF_UP)

        # Calculate final clean absolute grand payable amount
        total_value = (item_total + shipping_cost + handling_cost + tax_total) - discount_total

        # 🚨 MASTER SAFEGUARD BALANCE ENFORCEMENT:
        # Securely double-verify that total_value matches proforma_order.total_due_foreign perfectly.
        target_due_foreign = Decimal(str(proforma_order.total_due_foreign)).quantize(exponent, rounding=ROUND_HALF_UP)
        
        if total_value != target_due_foreign:
            drift = target_due_foreign - total_value
            if drift > Decimal('0.00'):
                handling_cost += drift
            else:
                discount_total += abs(drift)
            # Recalculate definitive balanced aggregate
            total_value = (item_total + shipping_cost + handling_cost + tax_total) - discount_total

        # Format values strictly matching currency configuration metrics
        fmt_item_total = fmt(item_total, integer=is_int)
        fmt_shipping = fmt(shipping_cost, integer=is_int)
        fmt_discount = fmt(discount_total, integer=is_int)
        fmt_tax = fmt(tax_total, integer=is_int)
        fmt_handling = fmt(handling_cost, integer=is_int)
        fmt_total_value = fmt(total_value, integer=is_int)
        fmt_zero = "0" if is_int else "0.00"

        # Safe client IP compilation across reverse proxies
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        ip = x_forwarded_for.split(',')[0].strip() if x_forwarded_for else request.META.get('REMOTE_ADDR')
        if order is None:
            # Dynamic recipient name fallback strategy shielding digital checkouts from empty parameters
            r_first = proforma_order.recipient_first_name
            r_last = proforma_order.recipient_last_name
            if not r_first or not r_last:
                if user and user.first_name:
                    r_first = user.first_name
                    r_last = user.last_name if user.last_name else "Customer"
                else:
                    email_handle = proforma_order.email.split('@')[0] if proforma_order.email else "Guest"
                    r_first = email_handle
                    r_last = "Buyer"

            _offer_session = request.session.get("offer_applied", {}) or {}
            _offer_code = (_offer_session.get("offer_code") or "").strip().upper() \
                if request.user.is_authenticated else ""

            order = Order.objects.create(
                user=user, order_number=proforma_invoice_number, email=proforma_order.email,
                recipient_first_name=r_first, 
                recipient_last_name=r_last,
                recipient_mobile_area=proforma_order.recipient_mobile_area if proforma_order.recipient_mobile_area else "",
                recipient_mobile_number=proforma_order.recipient_mobile_number if proforma_order.recipient_mobile_number else "",
                
                recipient_email=proforma_order.recipient_email,
                gift_message=proforma_order.gift_message,
                
                address_line_1=proforma_order.address_line_1, 
                address_line_2=proforma_order.address_line_2,
                city=proforma_order.city, 
                state_province_region=proforma_order.state_province_region,
                country=proforma_order.country if proforma_order.country else "XX", 
                postal_code=proforma_order.postal_code,
                delivery_note=proforma_order.delivery_note, 
                do_not_send_invoice=proforma_order.do_not_send_invoice,

                product_total=proforma_order.cart_total, 
                shipping_cost=proforma_order.shipping_cost,
                discount=proforma_order.discount, 
                tax=proforma_order.tax, 
                voucher_applied=proforma_order.voucher_applied,
                total_due=proforma_order.total_due, 
                product_total_foreign=proforma_order.cart_total_foreign,
                shipping_cost_foreign=proforma_order.shipping_cost_amount_foreign, 
                discount_foreign=proforma_order.discount_amount_foreign,        
                tax_foreign=proforma_order.tax_amount_foreign, 
                voucher_applied_foreign=proforma_order.applied_voucher_amount_foreign,  
                total_due_foreign=proforma_order.total_due_foreign, 
                locked_exchange_rate=proforma_order.locked_exchange_rate,
                currency_code=proforma_order.currency_code,
                offer_code=_offer_code,
                ip=ip, 
                is_ordered=False, 
                order_status="New"
            )

        # 4. Construct modern SDK Request payload objects explicitly
        amount_breakdown = AmountBreakdown(
            item_total=Money(currency_code=foreign_currency_code, value=fmt_item_total),
            shipping=Money(currency_code=foreign_currency_code, value=fmt_shipping),
            handling=Money(currency_code=foreign_currency_code, value=fmt_handling),
            tax_total=Money(currency_code=foreign_currency_code, value=fmt_tax),
            discount=Money(currency_code=foreign_currency_code, value=fmt_discount),
            insurance=Money(currency_code=foreign_currency_code, value=fmt_zero),
            shipping_discount=Money(currency_code=foreign_currency_code, value=fmt_zero)
        )

        purchase_unit = PurchaseUnitRequest(
            reference_id=str(proforma_order.proforma_order_number),
            amount=AmountWithBreakdown(currency_code=foreign_currency_code, value=fmt_total_value, breakdown=amount_breakdown),
            items=items
        )

        order_request = OrderRequest(
            intent=CheckoutPaymentIntent.CAPTURE,
            purchase_units=[purchase_unit],
            application_context=OrderApplicationContext(
                brand_name="Hṛdayadīpa｜心燈",
                user_action=OrderApplicationContextUserAction.PAY_NOW,
                return_url=request.build_absolute_uri(f"/orders/order_complete/?order_number={proforma_order.proforma_order_number}"),
                cancel_url=request.build_absolute_uri("/carts/cart/")
            )
        )

        # 🎯 FIX: Wrap the OrderRequest wrapper inside a positional configuration dictionary 
        orders_controller = client.orders  
        
        api_response = orders_controller.create_order({
            "body": order_request
        })
        
        # 🎯 FIX: Parse the resulting data stream utilizing the official SDK serialization utility
        if api_response.status_code in [200, 201]:
            # Deserialize the native SDK body string safely into a clean JSON structure
            serialized_body = APIHelper.json_serialize(api_response.body)
            result_json = json.loads(serialized_body)
            
            print(f"PayPal Transaction Initialized Successfully! ID: {result_json.get('id')}")
            return JsonResponse({"id": result_json.get("id")}, status=200)
        else:
            # The old L4 stamp-clear (ProformaInvoice.payment_started_at=None)
            # was removed 2026-12-12 along with force_takeover_voucher. The
            # field itself was deleted, so referencing it here raised
            # FieldError on the error branch — turning a clean 400 JSON
            # response into a 500. Nothing replaces it: the finalized-cart
            # and drift guards cover what the takeover flow used to.
            print(f"PayPal API Error Status: {api_response.status_code} | Body: {api_response.body}")
            return JsonResponse({"error": "PayPal rejected order configuration parameters."}, status=400)

    except ProformaInvoice.DoesNotExist:
        print("proforma invoice doesn't exist")
        return JsonResponse({"error": "Invoice profile target invalid"}, status=404)
    except Exception as e:
        print(f"PayPal Order Generation Failure: {str(e)}")
        return JsonResponse({"error": f"Internal stock evaluation failure: {str(e)}"}, status=400)


@require_POST
def capture_paypal_order(request):
    """
    Executes remote capture validations using orders_controller.capture_order().
    Locks rows atomically to execute sold variation inventory adjustments safely.
    """
    paypal_order_id = request.GET.get("paypal_order_id")
    proforma_invoice_number = request.GET.get("invoice") 
    orders_controller = client.orders
    
    try:
        # Pass a single dictionary with "id" as a positional parameter
        capture_response = orders_controller.capture_order({"id": paypal_order_id})
        
        # Verify status code limits on the network instance wrapper
        if 200 <= capture_response.status_code <= 299:
            # Safely deserialize the typed model object using official ApiHelper
            json_data = APIHelper.json_serialize(capture_response.body)
            capture_res_data = json.loads(json_data)
            
            purchase_unit = capture_res_data['purchase_units'][0]
            capture_object = purchase_unit['payments']['captures'][0]
            
            transaction_id = capture_object['id']
            payment_status = capture_object['status'] 
            fx_amount_paid = Decimal(str(capture_object["amount"]["value"]))
            fx_currency_code = capture_object["amount"]["currency_code"].upper().strip()
            
            try:
                # Open blocking transaction context boundary to isolate thread allocations safely
                with transaction.atomic():
                    proforma_order = ProformaInvoice.objects.select_for_update().get(proforma_order_number=proforma_invoice_number, is_ordered=False)

                    # Mark-off coupons/promotions if applicable.
                    # A ValidationError here means the perk's max_uses was
                    # consumed between apply_offer and capture — a race the
                    # customer cannot see or fix. The exception propagates
                    # out of the atomic block (rolling it back), and is
                    # caught by the dedicated `except ValidationError`
                    # clause below, which returns a structured OFFER_CONFLICT
                    # response carrying the capture ID. The customer has
                    # already been charged by this point; the response is
                    # what support uses to trace and refund.
                    offer_session = request.session.get("offer_applied", {})
                    offer_code = offer_session.get("offer_code")
                    if offer_code and request.user.is_authenticated:
                        mark_off_perk_at_checkout(
                            request.user, offer_code,
                            session_key=request.session.session_key or "",
                        )

                    # Safely get or create the order on the fly
                    order, order_created = Order.objects.select_for_update().get_or_create(
                        order_number=proforma_invoice_number,
                        defaults={
                            "user": proforma_order.user,
                            "email": proforma_order.email,
                            "recipient_first_name": proforma_order.recipient_first_name,
                            "recipient_last_name": proforma_order.recipient_last_name,
                            "recipient_mobile_area": proforma_order.recipient_mobile_area,
                            "recipient_mobile_number": proforma_order.recipient_mobile_number,
                            "recipient_email": proforma_order.recipient_email,
                            "gift_message": proforma_order.gift_message,
                            "address_line_1": proforma_order.address_line_1,
                            "address_line_2": proforma_order.address_line_2,
                            "city": proforma_order.city,
                            "state_province_region": proforma_order.state_province_region,
                            "country": proforma_order.country,
                            "postal_code": proforma_order.postal_code,
                            "delivery_note": proforma_order.delivery_note,
                            "do_not_send_invoice": proforma_order.do_not_send_invoice,
                            "destination_tax_id": proforma_order.destination_tax_id,
                            "offer_code": (offer_code or "").strip().upper() if request.user.is_authenticated else "",
                            "product_total": proforma_order.cart_total,
                            "shipping_cost": proforma_order.shipping_cost,
                            "discount": proforma_order.discount,
                            "tax": proforma_order.tax,
                            "voucher_applied": proforma_order.voucher_applied,
                            "total_due": proforma_order.total_due,
                            "product_total_foreign": proforma_order.cart_total_foreign,
                            "shipping_cost_foreign": proforma_order.shipping_cost_amount_foreign,
                            "discount_foreign": proforma_order.discount_amount_foreign,
                            "tax_foreign": proforma_order.tax_amount_foreign,
                            "voucher_applied_foreign": proforma_order.applied_voucher_amount_foreign,
                            "total_due_foreign": proforma_order.total_due_foreign,
                            "locked_exchange_rate": proforma_order.locked_exchange_rate,
                            "currency_code": proforma_order.currency_code,
                            "is_ordered": False,
                            "order_status": "Processing"
                        }
                    )

                    order.recipient_email = proforma_order.recipient_email
                    order.gift_message = proforma_order.gift_message
                    # Backfill offer_code: create_paypal_order may have
                    # created the Order row without it (order_created=False
                    # means get_or_create's defaults are ignored). Setting
                    # it here ensures reverse_perk_usage_at_cancellation has
                    # the code to reverse on a later cancellation. Also
                    # handles legacy orders created before create_paypal_order
                    # was patched.
                    if offer_code and request.user.is_authenticated:
                        order.offer_code = (offer_code or "").strip().upper()
                    
                    active_cart = proforma_order.cart
                    cart_items = CartItem.objects.filter(cart=active_cart, is_active=True)
    
                    # 🎯 FINAL LAST-SECOND RACE CONDITION PROTECTION BLOCK
                    for item in cart_items:
                        variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)
                        if variation.stock < item.quantity:
                            raise ValueError(f"Race condition stock failure caught for {variation}")
                        
                    # Process voucher deductions instantly if applied to cart session
                    voucher_session = request.session.get("applied_voucher", {})
                    voucher_to_spend = Decimal(
                        str(voucher_session.get("applied_voucher_amount", "0")).replace(",", "")
                    )

                    # ── Backlog 65 unit 3: voucher-drift refusal ──
                    # The session's applied_voucher_amount must agree with the proforma
                    # this capture is being applied to, AND this session must still hold
                    # the CustomerVoucher locks that back that amount. If either drifts,
                    # another cart superseded this one (or the proforma was rewritten)
                    # between checkout and capture, and we must not charge against a
                    # stale figure. See VoucherDriftError's docstring for the
                    # distinction from VoucherBalanceError, which fires later if the
                    # amount is merely too high for the current balance.
                    if voucher_to_spend > 0:
                        assert_session_voucher_drift_free(
                            request.user,
                            request.session.session_key or "",
                            voucher_to_spend,
                            Decimal(str(proforma_order.voucher_applied)),
                        )
                        session_key = request.session.session_key or ""
                        voucher_changes = execute_atomic_voucher_deduction(request.user, session_key, voucher_to_spend)
                        for change in voucher_changes:
                            OrderVoucherUsage.objects.create(
                                order=order,
                                voucher=change['voucher_instance'],
                                amount_deducted=change['amount']
                            )
                            _record_voucher_ledger(
                                change['voucher_instance'],
                                -change['amount'],   # negative because it's a debit
                                'USAGE',
                                reference_order=order,
                            )

                    # Create permanent Payment entry storing explicit authorized configurations
                    payment = Payment.objects.create(
                        user=request.user if request.user.is_authenticated else None,
                        invoice=proforma_order, 
                        order_id=capture_res_data["id"], 
                        payment_id=transaction_id,
                        payer_id=capture_res_data.get("payer", {}).get("payer_id"), 
                        payment_method='PayPal',
                        amount_paid=fx_amount_paid, 
                        currency=fx_currency_code,
                        exchange_rate=proforma_order.locked_exchange_rate, 
                        cny_equivalent=order.total_due,
                        status="Completed" if payment_status == "COMPLETED" else "Pending"
                    )
                    
                    order.payment = payment
                    order.is_ordered = True
                    order.ordered_at = timezone.now()
                    order.update_fulfillment_status()
                    order.save(update_fields=['payment', 'is_ordered', 'ordered_at'])
                    
                    created_vouchers = []

                    # Relocate items securely over to structural OrderProduct tables
                    for item in cart_items:
                        variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)

                        # ── Instant-digital quantity-1 guard ────────────────────────────
                        # place_order enforces a single-copy ceiling on instant-digital
                        # lines because the download is licensed once. The PayPal path
                        # historically did not, on the reasoning that the cart already caps
                        # at 1 (see add_to_cart_htmx). But a stale cart or a forged POST
                        # can still present quantity > 1 here, and the line would be
                        # created with the wrong quantity. Mirror place_order's guard so
                        # both purchase paths enforce the same ceiling.
                        #
                        # Raising ValueError lands in the existing `except ValueError as
                        # stock_err` handler below. That is intentional: from the customer's
                        # perspective the outcome is the same as a stock conflict — the
                        # charge went through, the order did not, support must resolve.
                        # The message is different, though, so the customer knows the cause
                        # is a single-copy limit, not inventory.
                        if variation.is_instant_eproduct and item.quantity > 1:
                            raise ValueError(
                                f"數位產品 [{variation.product.product_name}] 單筆訂單限購 1 件"
                                f"｜Instant-digital items are limited to one copy per order."
                            )
                        
                        # Create the OrderProduct line history row accurately tracking customer intents
                        order_prod = OrderProduct.objects.create(
                            order=order, 
                            payment=payment, 
                            user=request.user if request.user.is_authenticated else None,
                            product=variation.product,
                            product_variation=variation,
                            quantity=item.quantity,
                            product_price=variation.price,
                            ordered=True,
                            fulfilled_by=variation.product.creator,
                            fulfillment_started_at=timezone.now(),
                            sold_at=timezone.now(),
                        )
                    
                        # Stock was already deducted by create_paypal_order
                        # (31:00 stock-lock). Do NOT re-deduct here.
                        # The only exception is when a race let two
                        # captures through, which assert_session_voucher_drift_free
                        # and the OrderProduct guards already prevent.
                        # (Kept as an explicit comment so future readers
                        # do not "restore" the deduction.)
                        # 🎯 ATOMIC CASH VOUCHER GENERATION ENGINE

                        if variation.product.is_voucher:
                            buyer_email = proforma_order.email.strip().lower()
                            recipient_email = (proforma_order.recipient_email or "").strip().lower()
                            is_gift = recipient_email and recipient_email != buyer_email

                            for _ in range(item.quantity):
                                voucher = CustomerVoucher.objects.create(
                                    value=variation.price,
                                    balance=variation.price,
                                    purchaser_email=proforma_order.email,
                                    owner=None if is_gift else request.user,
                                    registered_email=proforma_order.recipient_email if is_gift else proforma_order.email,
                                    is_claimed=False if is_gift else True,
                                    claimed_date=None if is_gift else timezone.now(),
                                    is_used=False
                                )
                                _record_voucher_ledger(voucher, voucher.value, 'TOPUP')
                                if is_gift:
                                    reg_link = voucher.generate_registration_link(request)
                                    transaction.on_commit(
                                        lambda v_id=voucher.id, link=reg_link: send_gift_voucher_email_task.delay(v_id, link)
                                    )
                                created_vouchers.append(voucher)

                            order_prod.is_dispatched = True
                            order_prod.dispatched_at = timezone.now()   # 🌟 NEW
                            order_prod.save(update_fields=['is_dispatched', 'dispatched_at'])

                        elif getattr(variation.product, 'is_digital', False) and getattr(variation.product, 'digital_fulfillment_type', 'INSTANT') == 'INSTANT':
                            from orders.utils import issue_download_token
                            issue_download_token(order_prod)

                    # Any line that existed before this capture (e.g. a
                    # prior attempt) gets stamped too.
                    order.items.filter(sold_at__isnull=True).update(sold_at=timezone.now())

                    # Snapshot commission + discount attribution
                    for op in OrderProduct.objects.filter(order=order):
                        from orders.utils import snapshot_line_commission
                        snapshot_line_commission(op, op.product_variation)

                    applied_perk_code = (offer_session.get("offer_code") or "").strip().upper()
                    if applied_perk_code:
                        from accounts.models import Perk
                        from orders.utils import allocate_platform_perk
                        applied_perk = Perk.objects.filter(
                            code=applied_perk_code, is_active=True,
                        ).first()
                        if applied_perk:
                            allocate_platform_perk(order, applied_perk)
                            
                    # After handling individual lines, automatically evaluate if order needs an upgraded order status!
                    order.update_fulfillment_status() # Covered in Step 4 below
                    order.save(update_fields=['order_status'])

                    # 8. SYSTEM CLEANUP (CORRECTED ORDER OF OPERATIONS)
                    proforma_order.is_ordered = True

                    # 🌟 Cache a local reference to the active cart BEFORE wiping it from the model
                    active_cart = proforma_order.cart

                    if active_cart:
                        # 1. Physically wipe the items out of the database to drop header counts to 0
                        active_cart.cartitem_set.all().delete()
                        
                        # 2. Delete temporary snapshot entries from CheckoutInfo using the exact cart reference
                        CheckoutInfo.objects.filter(cart=active_cart).delete()

                    # 🌟 Sever the relationship link only after your wipes complete successfully
                    proforma_order.cart = None
                    proforma_order.save()

                # ─────────────────────────────────────────────────────────────────
                # 🔒 SECURE AUTHORIZATION & SESSION MATRIX (Outside Transaction Lock)
                # ─────────────────────────────────────────────────────────────────
                # 1. Clear completed checkout configurations from session cache
                for session_key in ["applied_voucher", "offer_applied", "shipping_data", "active_proforma_id"]:
                    request.session.pop(session_key, None)

                # 2. Add the order number to the guest session whitelist
                accessible = request.session.get("accessible_receipts", [])
                if proforma_invoice_number not in accessible:
                    accessible.append(proforma_invoice_number)
                    request.session["accessible_receipts"] = accessible
                
                # 3. 🚀 THE CRITICAL FIX: Explicitly force Django to write and save the session rows 
                # to the database right now. This ensures the cookie is active before the frontend SDK redirects.
                request.session.save()

                # 4. Trigger order notification email safely via post-commit hooks
                transaction.on_commit(lambda: send_order_confirmation_email_task.delay(order.order_number))

                print(f"💰 [PayPal Capture Success] Invoice {proforma_invoice_number} cleared. Session authorized safely.")
                return JsonResponse({"status": "SUCCESS", "transaction_id": transaction_id, "order_number": proforma_invoice_number}, status=200)

            except ValueError as stock_err:
                logger.critical(f"⚠️ PAYPAL CHARGED BUT OUT OF STOCK: Invoice {proforma_invoice_number}. Error: {str(stock_err)}")
                return JsonResponse({
                    "status": "STOCK_CONFLICT",
                    "error": "Payment captured successfully, but one or more items ran out of stock. Our support team will contact you shortly to arrange a fulfillment update or refund.",
                    "order_number": proforma_invoice_number,
                    "transaction_id": transaction_id
                }, status=200)

            except ValidationError as perk_err:
                # Perk max_uses was consumed between apply_offer and capture.
                # The transaction rolled back — no Order row, no Payment row.
                # But PayPal has already charged. Report the capture ID so
                # support can trace and refund.
                logger.warning(
                    "PayPal capture: OFFER_CONFLICT for invoice %s. "
                    "Capture %s. Error: %s",
                    proforma_invoice_number, transaction_id, perk_err,
                )
                return JsonResponse({
                    "status": "OFFER_CONFLICT",
                    "transaction_id": transaction_id,
                    "title": "Offer Code Unavailable｜優惠碼已失效",
                    "text": (
                        "Your payment was processed successfully, but the offer "
                        "code on this order is no longer valid. Our support team "
                        "will contact you to finalise the discount or issue a "
                        "partial refund.<br>"
                        "您的付款已成功處理，但此訂單套用的優惠碼已失效。"
                        "我們的客服團隊將盡快與您聯繫，以完成優惠折抵或辦理部分退款。"
                        "<br><br>"
                        f"<b>Transaction ID｜交易編號：</b> "
                        f"<code>{transaction_id}</code>"
                    ),
                }, status=200)

            except VoucherBalanceError as voucher_err:
                # execute_atomic_voucher_deduction raises this when a
                # voucher-applied cart reaches capture but the balance
                # was consumed between apply_voucher and the capture
                # call. Same shape as the offer conflict — the charge
                # went through, the order did not, and support needs
                # the capture ID to trace and refund.
                #
                # The transaction rolled back. No Order row, no Payment
                # row. The customer sees a specific message pointing at
                # the wallet, not a generic "Order Sync Failed".
                logger.warning(
                    "PayPal capture: VOUCHER_BALANCE_CONFLICT for invoice %s. "
                    "Capture %s. Error: %s",
                    proforma_invoice_number, transaction_id, voucher_err,
                )
                return JsonResponse({
                    "status": "VOUCHER_BALANCE_CONFLICT",
                    "transaction_id": transaction_id,
                    "title": "Insufficient Voucher Balance｜現金券餘額不足",
                    "text": (
                        "Your payment was processed successfully, but the "
                        "voucher balance applied to this order is no longer "
                        "sufficient. Our support team will contact you to "
                        "finalise the order or issue a partial refund.<br>"
                        "您的付款已成功處理，但此訂單套用的現金券餘額已不足。"
                        "我們的客服團隊將盡快與您聯繫，以完成訂單或辦理部分退款。"
                        "<br><br>"
                        f"<b>Transaction ID｜交易編號：</b> "
                        f"<code>{transaction_id}</code>"
                    ),
                }, status=200)

            except VoucherDriftError as drift_err:
                # Another cart superseded this one between checkout and capture,
                # or the proforma was rewritten. The transaction rolled back —
                # no Order row, no Payment row — but PayPal has already charged.
                # Report the capture ID so support can trace and refund.
                logger.warning(
                    "PayPal capture: VOUCHER_DRIFT_CONFLICT for invoice %s. "
                    "Capture %s. Error: %s",
                    proforma_invoice_number, transaction_id, drift_err,
                )
                return JsonResponse({
                    "status": "VOUCHER_DRIFT_CONFLICT",
                    "transaction_id": transaction_id,
                    "title": "Cart Superseded｜購物車已被取代",
                    "text": (
                        "Your payment was processed successfully, but the voucher "
                        "amount on this order is no longer valid — another cart "
                        "has claimed the voucher balance. Our support team will "
                        "contact you to finalise the order or issue a refund.<br>"
                        "您的付款已成功處理，但此訂單的現金券金額已失效——"
                        "另一個購物車已佔用該現金券餘額。我們的客服團隊將盡快"
                        "與您聯繫，以完成訂單或辦理退款。"
                        "<br><br>"
                        f"<b>Transaction ID｜交易編號：</b> "
                        f"<code>{transaction_id}</code>"
                    ),
                }, status=200)

        else:
            return JsonResponse({"error": "Gateway capture execution verification failed"}, status=capture_response.status_code)

    except ProformaInvoice.DoesNotExist:
        return JsonResponse({"error": "Order target invalid or already fully processed"}, status=400)
    except Exception as e:
        logger.exception(f"💥 Capture Processing Exception: {str(e)}")
        return JsonResponse({"error": "Internal database synchronization error"}, status=500)


@require_POST
def abandon_paypal_order(request):
    """
    Restore the stock and unfinalize the cart when the customer
    dismisses the PayPal modal without approving.

    Pairs with create_paypal_order's stock-deduct-and-finalize. The
    modal-cancel path (main.js onCancel / onError) calls this endpoint
    to reverse the lock. If the customer's browser crashes or the
    network drops, the cart remains finalized with stock deducted
    until support intervenes — this is a known limitation and a
    candidate for a background cleanup task in a future session.
    """
    from carts.models import ProformaInvoice

    proforma_invoice_number = request.GET.get("invoice")
    if not proforma_invoice_number:
        return JsonResponse({"status": "ignored", "reason": "no invoice"}, status=400)
    if not request.user.is_authenticated:
        return JsonResponse({"status": "ignored", "reason": "anonymous"}, status=403)

    try:
        with transaction.atomic():
            invoice = ProformaInvoice.objects.select_for_update().get(
                proforma_order_number=proforma_invoice_number,
                user=request.user,
                is_ordered=False,
            )
            cart = invoice.cart
            if cart is None:
                return JsonResponse({"status": "noop"}, status=200)

            # Restore stock for every line in the cart. create_paypal_order
            # deducted these; abandon reverses the deduction.
            cart_items = CartItem.objects.filter(cart=cart, is_active=True)
            for item in cart_items:
                if item.product_variation is None:
                    continue
                variation = ProductVariation.objects.select_for_update().get(
                    id=item.product_variation.id
                )
                if not variation.is_instant_eproduct:
                    variation.stock += item.quantity
                    variation.save(update_fields=['stock'])

            # Clear the finalized marker only if THIS session finalized
            # it. If another session somehow finalized the same cart,
            # leave it alone — the caller is not the finalizer.
            if cart.finalized_by_session == (request.session.session_key or ""):
                cart.finalized_at = None
                cart.finalized_by_session = None
                cart.save(update_fields=['finalized_at', 'finalized_by_session'])
    except ProformaInvoice.DoesNotExist:
        return JsonResponse({"status": "not_found"}, status=404)

    return JsonResponse({"status": "ok"}, status=200)


# def paypal_order_failure(request, order_id=None):
#     user = request.user
#     context = {"user": user, "order_id": order_id, "page_title": "Payment Failed｜支付失敗"}
#     return render(request, "orders/payment_failure.html", context)
