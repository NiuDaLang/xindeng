# orders/views.py
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from carts.models import ProformaInvoice
from carts.forms import ProformaInvoiceForm
from xindeng import settings
from accounts.data import COUNTRY_CODE, CURRENCY_SYMBOL, INTEGER_CURRENCIES
from core.policies import BANK_HOLD_HOURS, CANCELLATION_ADMIN_FEE_RATE
from accounts.models import CustomerVoucher, Perk
from accounts.evaluators import PerkEvaluator
from .models import Payment, Order, OrderProduct, OrderVoucherUsage
from django.db import transaction
from django.http import FileResponse, Http404
from .utils import (
    generate_order_confirmation_pdf, format_accounting_currency, 
    mark_off_perk_at_checkout, execute_atomic_voucher_deduction, 
    reverse_perk_usage_at_cancellation, VoucherBalanceError,
    snapshot_line_commission, allocate_platform_perk, _record_voucher_ledger,
    VoucherDriftError, assert_session_voucher_drift_free
)
from django.utils import timezone
from django.contrib import messages
from datetime import timedelta
from django.contrib.humanize.templatetags.humanize import intcomma
from decimal import Decimal
from accounts.models import UserProfile, Address
from store.models import ProductVariation, DigitalDownloadToken
from django.http import HttpResponse
from django.core.exceptions import ValidationError
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST, require_http_methods
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from .tasks import send_inquiry_notification_email_task, send_cancellation_initiation_email_task, send_gift_receiver_revocation_email_task, send_cancellation_completion_email_task
from store.models import DigitalDownloadToken
from pathlib import Path
from carts.models import Cart
from carts.views import _cart_id
from django.contrib.auth import get_user_model
from .models import OrderInquiry
from django.http import JsonResponse
from django.urls import reverse
from carts.models import CartItem, CheckoutInfo
from .tasks import send_gift_voucher_email_task, send_e_product_email_task, send_order_confirmation_email_task

import json
import decimal
import logging

from .tasks import check_and_expire_hold, send_bank_hold_confirmation_email_task

logger = logging.getLogger(__name__)


def place_order(request, proforma_invoice_no):
    """
    Handles the offline payment workflow path. Initializes the stock hold parameters,
    creates the Order record as UNPAID (is_ordered=False), and dispatches hold notices.
    """
    try:
        proforma_invoice = ProformaInvoice.objects.get(proforma_order_number=proforma_invoice_no)
        print("proforma_invoice.email: ", proforma_invoice.email)
        # Safeguard: Bounces them to receipt if already finalized
        if proforma_invoice.is_ordered:
            return redirect(f"/orders/order_complete/?order_number={proforma_invoice_no}&method=bank")

        # ── NEW: Validate applied voucher against DB ──
        # If another session silently recovered A's lock via the
        # abandonment flow, A's session may still show "¥50 applied"
        # even though the lock now belongs to B. refresh_applied_voucher_lock
        # re-acquires (or wipes) to bring the session into agreement with the
        # DB. Without this, A lands on the Place Order page with a stale
        # "¥50 applied", and only discovers the loss at payment time.
        if request.user.is_authenticated and proforma_invoice.cart:
            from carts.utils import refresh_applied_voucher_lock
            _voucher_before = Decimal(
                str(request.session.get("applied_voucher", {})
                    .get("applied_voucher_amount", "0")).replace(",", "")
            )
            refresh_applied_voucher_lock(request, proforma_invoice.cart)
            _voucher_after = Decimal(
                str(request.session.get("applied_voucher", {})
                    .get("applied_voucher_amount", "0")).replace(",", "")
            )
            if _voucher_before > 0 and _voucher_after == 0:
                msg = (
                    "Your voucher was released because another cart claimed "
                    "the balance. Please reapply.｜您的現金券已被另一個購物車"
                    "佔用，請重新套用。"
                )
                if request.headers.get("HX-Request"):
                    response = HttpResponse("", status=200)
                    response["HX-Redirect"] = "/carts/cart/"
                    messages.warning(request, msg)
                    return response
                messages.warning(request, msg)
                return redirect("cart")

        # ─────────────────────────────────────────────────────────────
        # 🔄 SELF-HEAL: ProformaInvoice currency drift
        # ─────────────────────────────────────────────────────────────
        # ProformaInvoice is frozen at the rate from the checkout() POST.
        # CheckoutInfo is re-written on every checkout() call (GET or POST),
        # so a currency switch while the user is on the payment page — or a
        # back-navigation to checkout() followed by a forward to place_order
        # — leaves the invoice rendering the old currency's figures under a
        # new currency label. Heal it before any *_foreign field is read.
        #
        # The heal recomputes every *_foreign field from its CNY base × the
        # fresh rate. It does NOT recompute total_due_foreign by summing the
        # recomputed component fields — that would introduce a rounding
        # mismatch at the .xx5 boundary because each component quantizes
        # independently. Recompute total_due_foreign from
        # total_due × fresh_rate, matching update_total_payable's shape.
        # See F60 and the 2026-11-07 8a/8b design discussion.
        cookie_currency = request.COOKIES.get('user_currency', 'HKD').upper().strip()
        invoice_currency = (proforma_invoice.currency_code or '').upper().strip()

        if invoice_currency and invoice_currency != cookie_currency:
            from carts.utils import get_or_lock_checkout_rate
            from core.currency import quantize_amount
            fresh_rate = get_or_lock_checkout_rate(request, cookie_currency)

            def _fx(cny_amount):
                return quantize_amount(
                    Decimal(str(cny_amount)) * fresh_rate, cookie_currency
                )

            proforma_invoice.cart_total_foreign = _fx(proforma_invoice.cart_total)
            proforma_invoice.shipping_cost_amount_foreign = _fx(proforma_invoice.shipping_cost)
            proforma_invoice.discount_amount_foreign = _fx(proforma_invoice.discount)
            proforma_invoice.tax_amount_foreign = _fx(proforma_invoice.tax)
            proforma_invoice.applied_voucher_amount_foreign = _fx(proforma_invoice.voucher_applied)
            proforma_invoice.total_due_foreign = _fx(proforma_invoice.total_due)
            proforma_invoice.locked_exchange_rate = fresh_rate
            proforma_invoice.currency_code = cookie_currency
            proforma_invoice.save(update_fields=[
                'cart_total_foreign', 'shipping_cost_amount_foreign',
                'discount_amount_foreign', 'tax_amount_foreign',
                'applied_voucher_amount_foreign', 'total_due_foreign',
                'locked_exchange_rate', 'currency_code',
            ])

       # 🌟 BACKUP LOCKPOINT: Ensure an unauthenticated checkout hasn't snuck through with a member email
        if not request.user.is_authenticated and proforma_invoice.email:
            User = get_user_model()
            print("User: ", User)
            if User.objects.filter(email__iexact=proforma_invoice.email).exists():
                request.session["prior_session_key"] = _cart_id(request)
                request.session["next_url"] = request.path
                request.session.modified = True
                print("place order next_url: ", request.session.get("next_url"))
                if request.headers.get("HX-Request"):
                    response = HttpResponse("&nbsp;", status=200)
                    response["HX-Trigger"] = json.dumps({
                        "errorMssg": {
                            "title": "Login Required｜請先登入",
                            "text": "Please log in to complete this transaction.<br>檢測到此電子郵件已註冊會員。請先登入以合併您的購物車並完成交易！",
                            "redirect_url": "/accounts/login/" # Replace with your login URL path
                        }
                    })
                    return response
                
                messages.warning(request, "Please log in to your account to continue checkout.｜該電子郵件已註冊。請先登入會員帳號以繼續結帳。")
                return redirect("login")

        cart_items = proforma_invoice.cart.cartitem_set.all() if proforma_invoice.cart else []

        foreign_currency_code = request.COOKIES.get('user_currency') or request.session.get('user_currency', 'HKD')
        country_code = COUNTRY_CODE.get(foreign_currency_code, 'HK')
        is_integer = foreign_currency_code in INTEGER_CURRENCIES

        # 🎯 TRACK COHESIVE RECIPIENT ACCURACY BOUNDARIES
        # If display_mode is digital, or if name values are missing, explicitly flag it False
        has_recipient_info = False
        if proforma_invoice.recipient_first_name and proforma_invoice.recipient_last_name:
            if proforma_invoice.recipient_first_name.strip() != "None" and proforma_invoice.recipient_last_name.strip() != "None":
                has_recipient_info = True                
        # -------------------------------------------------------------
        # 🔥 HANDLE BANK TRANSFER SUBMISSIONS DIRECTLY VIA NATIVE HTML/HTMX
        # -------------------------------------------------------------
        if request.method == "POST":
            action_method = request.POST.get("payment_method")
            # Finalized-cart bounce (Scope 2). A's session cannot place
            # an order against a cart that B already finalized — the
            # cart items are gone and the proforma is stale. Bounce back
            # to the cart view, whose own finalized check will issue a
            # fresh cart and SWAL.
            _po_cart = proforma_invoice.cart
            if (
                _po_cart
                and _po_cart.finalized_at is not None
                and _po_cart.finalized_by_session != request.session.session_key
            ):
                if request.headers.get("HX-Request"):
                    response = HttpResponse("", status=200)
                    response["HX-Redirect"] = "/carts/cart/"
                    return response
                return redirect("cart")
            if action_method == "BANK_TRANSFER":
                # ── Currency gate: bank transfer is only offered for HKD/CNY ──
                # The template already restricts the option, but this is a
                # defensive check in case a user forges the POST or a stale
                # tab submits with the wrong currency.
                if foreign_currency_code.upper() not in ("HKD", "CNY"):
                    if request.headers.get("HX-Request"):
                        response = HttpResponse("&nbsp;", content_type="text/html", status=200)
                        response["HX-Reswap"] = "none"
                        response["HX-Trigger"] = json.dumps({
                            "errorMssg": {
                                "title": "Payment Method Unavailable｜付款方式不可用",
                                "text": (
                                    "Bank transfer is only available for HKD and CNY "
                                    "settlements. Please choose another payment method.<br>"
                                    "銀行轉帳僅支援港幣與人民幣結算，請選擇其他付款方式。"
                                ),
                                "redirect_url": "/carts/place_order/" + proforma_invoice_no + "/",
                            }
                        })
                        return response
                    messages.error(request, "Bank transfer is only available for HKD/CNY.｜銀行轉帳僅支援港幣與人民幣。")
                    return redirect("place_order", proforma_invoice_no=proforma_invoice_no)

                expiry_time = timezone.now() + timedelta(hours=BANK_HOLD_HOURS)
                # expiry_time = timezone.now() + timedelta(minutes=60)
                # expiry_time = timezone.now() + timedelta(seconds=30)

                # 1. Fetch the active cart using an explicit row lock
                active_cart = proforma_invoice.cart
                if active_cart:
                    # 2. Break the direct relationship link with the user account 
                    # so this specific cart becomes an immutable historical log
                    active_cart.user = None
                    active_cart.cart_id = f"{active_cart.cart_id}_hold_{proforma_invoice_no}"
                    active_cart.save()
                    
                    # 3. Optional: Clear out session variables to prevent browser leaks
                    if 'cart_id' in request.session:
                        del request.session['cart_id']
                
                # 4. Generate a completely fresh, blank shopping bag for their next round of shopping
                if request.user.is_authenticated:
                    new_cart_id = _cart_id(request)
                    
                    # 🌟 THE SNAP FIX: Remove the 'defaults=' wrapper and assign 'cart_id' directly as a field argument!
                    new_cart, created = Cart.objects.update_or_create(
                        user=request.user,
                        defaults={'cart_id': new_cart_id}
                    )
                    request.session['cart_id'] = new_cart.id
                    print(f"🛒 FRESH CANVAS ENGAGED: Rotated Cart ID to {new_cart.id} for user {request.user.id}")                    

                try:
                    with transaction.atomic():
                        # Commit 4b-final: offer-drift refusal on place_order.
                        # Defense in depth for Scenario 8 — even if the user
                        # bookmarked or reloaded the checkout URL, this view
                        # refuses if the session's stored discount no longer
                        # matches the current cart.
                        _offer_session = request.session.get("offer_applied", {})
                        _offer_code = (_offer_session.get("offer_code") or "").strip().upper()
                        if _offer_code and request.user.is_authenticated:
                            from accounts.models import Perk
                            from orders.utils import compute_perk_discount_base
                            _place_perk = Perk.objects.filter(code=_offer_code, is_active=True).first()
                            if _place_perk:
                                _cart_for_check = proforma_invoice.cart
                                _current_base = compute_perk_discount_base(_cart_for_check, _place_perk)
                                if _place_perk.discount_type == 'percentage':
                                    _current_expected = (
                                        _current_base * _place_perk.discount_value / Decimal('100')
                                    ).quantize(Decimal('0.01'))
                                elif _place_perk.discount_type == 'fixed_amount':
                                    _current_expected = min(_place_perk.discount_value, _current_base).quantize(Decimal('0.01'))
                                else:
                                    _current_expected = Decimal('0.00')
                                _session_value = Decimal(
                                    str(_offer_session.get("discount_amount", "0")).replace(",", "")
                                )
                                if abs(_current_expected - _session_value) > Decimal('0.01'):
                                    request.session.pop("offer_applied", None)
                                    request.session.modified = True
                                    if request.headers.get("HX-Request"):
                                        response = HttpResponse("&nbsp;", status=200)
                                        response["HX-Reswap"] = "none"
                                        response["HX-Trigger"] = json.dumps({
                                            "errorMssg": {
                                                "title": "Cart Changed｜購物車已變更",
                                                "text": (
                                                    "Your cart has changed since this offer was applied. "
                                                    "Please reapply the offer to continue.<br>"
                                                    "自套用此優惠後購物車內容已變更，請重新套用優惠碼。"
                                                ),
                                                "redirect_url": "/carts/cart/",
                                            }
                                        })
                                        return response
                                    messages.warning(
                                        request,
                                        "Cart changed since offer applied. Please reapply.｜自套用優惠後購物車內容已變更，請重新套用優惠碼。",
                                    )
                                    return redirect("cart")
                        invoice = ProformaInvoice.objects.select_for_update().get(pk=proforma_invoice.pk)
                        if invoice.is_ordered:
                            return redirect(f"/orders/order_complete/?order_number={proforma_invoice_no}&method=bank")
                            
                        for item in cart_items:
                            variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)
                            if variation.stock < item.quantity:
                                out_of_stock_payload = {
                                    "title": "庫存不足｜Out of Stock Alert", 
                                    "text": f"Sorry, [{variation}] only has {variation.stock} units remaining.<br>抱歉，商品 [{variation}] 僅剩 {variation.stock} 件可用庫存，無法完成鎖定。", 
                                    "redirect_url": "/carts/cart/"}
                                response = HttpResponse("&nbsp;", content_type="text/html", status=200)
                                response["HX-Reswap"] = "none"
                                response["HX-Trigger"] = json.dumps({"errorMssg": out_of_stock_payload})
                                return response

                        voucher_session = request.session.get("applied_voucher", {})
                        voucher_to_spend = Decimal(str(voucher_session.get("applied_voucher_amount", "0")))

                        voucher_changes = []
                        if voucher_to_spend > 0 and request.user.is_authenticated:
                            session_key = request.session.session_key or ""
                            voucher_changes = execute_atomic_voucher_deduction(request.user, session_key, voucher_to_spend)

                        # 🎯 ATOMIC COUPON MARK-OFF EXECUTION
                        offer_session = request.session.get("offer_applied", {})
                        offer_code = offer_session.get("offer_code")

                        if offer_code and request.user.is_authenticated:
                            try:
                                # This will raise a ValidationError if coupon checks fail
                                mark_off_perk_at_checkout(
                                    request.user, offer_code,
                                    session_key=request.session.session_key or "",
                                )
                            except ValidationError as perk_err:
                                # Intercept and pass cleanly to your front-end SWAL handler
                                response = HttpResponse("&nbsp;", content_type="text/html", status=200)
                                response["HX-Reswap"] = "none"
                                response["HX-Trigger"] = json.dumps({
                                    "errorMssg": {
                                        "title": "Offer Verification Failed｜優惠校驗失敗",
                                        "text": str(perk_err.message),
                                        "redirect_url": "/carts/cart/"
                                    }
                                })
                                return response
                            
                        # 1. Update Proforma Invoice state parameters
                        invoice.payment_method = "BANK_TRANSFER"
                        invoice.inventory_hold_expiry = expiry_time
                        invoice.is_ordered = True
                        invoice.save()

                        # Finalize the cart so any other session sees
                        # it as checked out and is bounced.
                        if invoice.cart is not None:
                            invoice.cart.finalized_at = timezone.now()
                            invoice.cart.finalized_by_session = (
                                request.session.session_key or ""
                            )
                            invoice.cart.save(update_fields=[
                                'finalized_at', 'finalized_by_session',
                            ])

                        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
                        ip = x_forwarded_for.split(',')[0].strip() if x_forwarded_for else request.META.get('REMOTE_ADDR')

                        # 2. Map and generate the complementary permanent Order record
                        order, created = Order.objects.get_or_create(
                            order_number=invoice.proforma_order_number,
                            defaults={
                                "user": invoice.user,
                                "email": invoice.email, 
                                "recipient_first_name": invoice.recipient_first_name,
                                "recipient_last_name": invoice.recipient_last_name,
                                "recipient_mobile_area": invoice.recipient_mobile_area,
                                "recipient_mobile_number": invoice.recipient_mobile_number,

                                "recipient_email": invoice.recipient_email, # 🎯 Transfer Gift Email
                                "gift_message": invoice.gift_message,       # 🎯 Transfer Gift Message
                                
                                "address_line_1": invoice.address_line_1,
                                "address_line_2": invoice.address_line_2,
                                "city": invoice.city,
                                "state_province_region": invoice.state_province_region, 
                                "country": invoice.country,
                                "postal_code": invoice.postal_code,
                                "delivery_note": invoice.delivery_note,
                                "do_not_send_invoice": invoice.do_not_send_invoice,
                                "destination_tax_id": invoice.destination_tax_id,

                                "offer_code": (offer_code or "").strip().upper(),
                                
                                # Financial Totals Base CNY
                                "product_total": invoice.cart_total,
                                "shipping_cost": invoice.shipping_cost,
                                "discount": invoice.discount,
                                "tax": invoice.tax,
                                "voucher_applied": invoice.voucher_applied,
                                "total_due": invoice.total_due,
                                
                                # Foreign details
                                "product_total_foreign": invoice.cart_total_foreign,
                                "shipping_cost_foreign": invoice.shipping_cost_amount_foreign,
                                "discount_foreign": invoice.discount_amount_foreign,
                                "tax_foreign": invoice.tax_amount_foreign,
                                "voucher_applied_foreign": invoice.applied_voucher_amount_foreign,
                                "total_due_foreign": invoice.total_due_foreign,
                                "locked_exchange_rate": invoice.locked_exchange_rate,
                                "currency_code": invoice.currency_code,

                                "ip": ip,
                                "is_ordered": False,
                                "ordered_at": None,
                                "inventory_hold_expiry": expiry_time,
                                "order_status": "Hold_Pending"
                            }
                        )

                        # Ensure the Order is in the correct bank-hold state
                        # regardless of whether get_or_create found an existing
                        # row. A prior PayPal attempt on the same order_number
                        # may have left the row in `New` or `Processing`;
                        # the bank-transfer path must reset it to Hold_Pending
                        # so the fulfillment signal's guard fires correctly
                        # on subsequent OrderProduct creation, and so the
                        # order_complete page renders the hold countdown.
                        order.is_ordered = False
                        order.order_status = "Hold_Pending"
                        order.inventory_hold_expiry = expiry_time
                        order.save(update_fields=[
                            "is_ordered", "order_status", "inventory_hold_expiry",
                        ])

                        # 🎯 4. LOG DEDUCTION ENTRIES FOR POTENTIAL CANCELLATION REFUNDS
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

                        # 3. Process inventory deductions and create permanent OrderProduct snapshots
                        for item in cart_items:
                            variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)
                            
                            if variation.is_instant_eproduct:
                                # Enforce business rules: Limit infinite digital products to a single quantity unit per order
                                if item.quantity > 1:
                                    raise ValueError(f"數位產品 [{variation.product.product_name}] 單筆訂單限購 1 件")
                                # Ensure infinite products are always marked as available without crashing stock counters
                                if not variation.is_available:
                                    raise ValueError(f"數位產品 [{variation.product.product_name}] 目前已下架不可選購")
                            else:
                                # ── PHYSICAL & VOUCHER VALIDATION AND DEDUCTION ──────────────────
                                if variation.stock < item.quantity:
                                    raise ValueError(f"商品 [{variation}] 庫存不足")
                                
                                # Deduct physical/voucher warehouse stock
                                variation.stock -= item.quantity
                                
                            variation.save()
                            
                            # Save line item snapshot record attached to Order
                            OrderProduct.objects.create(
                                order=order,
                                user=invoice.user,
                                product=item.product_variation.product,
                                product_variation=item.product_variation,
                                quantity=item.quantity,
                                product_price=item.product_variation.price,
                                ordered=False,
                                fulfilled_by=variation.product.creator,   # 🌟 NEW — auto-attributed
                                fulfillment_started_at=timezone.now(),     # 🌟 NEW — payment just cleared
                            )

                        # Snapshot commission per line and allocate discount
                        # attribution if a campaign was applied. Both are
                        # no-ops if the order has no lines or no campaign.
                        for op in OrderProduct.objects.filter(order=order):
                            snapshot_line_commission(op, op.product_variation)

                        applied_perk_code = (offer_code or "").strip().upper()
                        if applied_perk_code:
                            from accounts.models import Perk
                            applied_perk = Perk.objects.filter(
                                code=applied_perk_code, is_active=True,
                            ).first()
                            if applied_perk:
                                allocate_platform_perk(order, applied_perk)

                        # 4. ADDRESS BOOK INJECTION
                        if request.user.is_authenticated and invoice.is_default_address is False:
                            user_profile, _ = UserProfile.objects.get_or_create(user=request.user)
                            
                            if invoice.display_mode in ["PHYSICAL", "PHYSICAL_AND_VOUCHER"]:
                                Address.objects.get_or_create(
                                    profile=user_profile,
                                    recipient_first_name=invoice.recipient_first_name,
                                    recipient_last_name=invoice.recipient_last_name,
                                    mobile_area=invoice.recipient_mobile_area,
                                    mobile_number=invoice.recipient_mobile_number,
                                    address_line_1=invoice.address_line_1,
                                    address_line_2=invoice.address_line_2,
                                    city=invoice.city,
                                    state_province_region=invoice.state_province_region,
                                    country=invoice.country,
                                    postal_code=invoice.postal_code,
                                    google_place_id=invoice.google_place_id,
                                    latitude=invoice.latitude,
                                    longitude=invoice.longitude,
                                    is_verified_by_google=invoice.is_verified_by_google,
                                )

                        # 🔒 INVALIDATE CURRENT CART ITEMS TO PREVENT DOUBLE CHECKOUTS
                        cart_items.update(is_active=False)

                        # 5. Clear out session configuration variables
                        for session_key in ["applied_voucher", "offer_applied", "shipping_data", "active_proforma_id"]:
                            request.session.pop(session_key, None)
                        request.session.modified = True

                        # 6. Decouple proforma instance link from the cart object
                        invoice.cart = None
                        invoice.save()

                    # 🔥 Trigger background processing safely outside atomic transaction lock block
                    transaction.on_commit(lambda: send_bank_hold_confirmation_email_task.delay(order.id))
                    transaction.on_commit(lambda: check_and_expire_hold.apply_async((order.id,), eta=expiry_time))
                    
                    if request.headers.get("HX-Request"):
                        response = HttpResponse("", status=200)
                        location_payload = {
                            "path": f"/orders/order_complete/?order_number={invoice.proforma_order_number}&method=bank",
                            "target": "body",      
                            "swap": "innerHTML"    
                        }
                        response["HX-Location"] = json.dumps(location_payload)
                        return response

                    # 💡 SECURE AUTHORIZATION: Whitelist this order number in the guest's session
                    accessible = request.session.get("accessible_receipts", [])
                    accessible.append(proforma_invoice_no)
                    request.session["accessible_receipts"] = accessible
                    request.session.modified = True
                        
                    return redirect(f"/orders/order_complete/?order_number={invoice.proforma_order_number}&method=bank")

                except VoucherBalanceError as voucher_err:
                    # execute_atomic_voucher_deduction raises this when the user's
                    # voucher pool can't cover the deduction. Pre-charge on this
                    # path, so no money has moved — send the customer back to the
                    # checkout page with a message rather than a 500.
                    messages.error(
                        request,
                        "Insufficient voucher balance. Please review your wallet and try again."
                        "｜現金券餘額不足，請檢查後重試。"
                    )
                    return redirect(request.META.get('HTTP_REFERER', '/'))

                except ValueError as stock_err:
                    print("stock_err")
                    messages.error(request, str(stock_err))
                    return redirect(request.META.get('HTTP_REFERER', '/'))

                
        # -------------------------------------------------------------
        # 💡 STANDARD GET RENDERING PIPELINE
        # -------------------------------------------------------------
        context = {
            "cart_items": cart_items,
            "cart_total_quantity": proforma_invoice.cart.get_items_count(),
            "proforma_invoice": proforma_invoice,
            "proforma_invoice_number": proforma_invoice.proforma_order_number,
            "foreign_currency_code": foreign_currency_code,
            "foreign_currency_symbol": CURRENCY_SYMBOL.get(foreign_currency_code, '$'),
            "locked_rate": proforma_invoice.locked_exchange_rate,
            "rate_expiry_timestamp": int(request.session.get("rate_expiry_timestamp", 0)),
            "page_title": f"Pay Order｜支付訂單號 {proforma_invoice_no}",
            "main_title": "Place Order｜支 付 訂 單",
            "sub_title_1": "Complete Purchase｜迎接寶貝",
            "bread_crumb_1": "Home｜首頁",
            "bread_crumb_2": "Pay Now｜訂單支付",
            "bread_crumb_1_url": "/",
            "bread_crumb_2_url": request.path,
            
            "paypal_client_id": settings.PAYPAL_CLIENT_ID,
            "is_integer": is_integer,
            "country_code": country_code,
            "display_mode": proforma_invoice.display_mode,
            "has_recipient_info": has_recipient_info,
        }
        return render(request, 'orders/place_order.html', context)
    
    except (ProformaInvoice.DoesNotExist, Http404):
        # 🌟 THE EXCEPTION FIX: Intercept missing links and route back to cart safely
        messages.warning(request, "This checkout session has expired or was removed.｜該結算單已過期或已被移除，請重新結算。")
        return redirect('cart')
    

def order_complete(request):
    """Renders final receipts cleanly. Handles refreshes and duplicate loads securely."""
    order_number = request.GET.get("order_number")
    transaction_id = request.GET.get("transaction_id")
    
    if not order_number:
        return redirect("home")
    
    try:
        proforma_invoice = ProformaInvoice.objects.get(proforma_order_number=order_number, is_ordered=True)
    except ProformaInvoice.DoesNotExist:
        messages.info(request, "Order details not found or session expired.｜找不到該訂單明細，可能已被封存或重置。")
        return redirect("cart")

    # ─────────────────────────────────────────────────────────────
    # 🔒 AUTHENTICATION & ACCESS SANITATION GATEWAY
    # ─────────────────────────────────────────────────────────────
    # Check if the invoice is associated with a registered member account
    if hasattr(proforma_invoice, 'user') and proforma_invoice.user:
        if not request.user.is_authenticated or request.user != proforma_invoice.user:
            messages.error(request, "Unauthorized access to this receipt.｜您無權查看此訂單明細。")
            return redirect("home")
    else:
        # For Anonymous Guest Checkout: Verify against a temporary session whitelist
        allowed_receipts = request.session.get("accessible_receipts", [])
        if order_number not in allowed_receipts:
            messages.error(request, "Receipt viewing window has expired.｜訂單查閱授權已過期。")
            return redirect("home")
    
    order = None
    ordered_products = []
    payment = None
    is_bank_transfer = (proforma_invoice.payment_method == "BANK_TRANSFER")

    foreign_currency_code = request.COOKIES.get('user_currency', 'HKD')
    foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, f"{foreign_currency_code} ")
    is_integer = foreign_currency_code in INTEGER_CURRENCIES
    cny_symbol = '¥'

    # 🌟 FIX UNBOUND LOCAL VARIABLE ERRORS BY DEFINING ANCHOR baselines
    base_product_total = Decimal("0.00")
    base_shipping_cost = Decimal("0.00")
    base_discount = Decimal("0.00")
    base_voucher = Decimal("0.00")
    base_total_due = Decimal("0.00")

    if is_bank_transfer:
        main_title = "Order Hold Confirmed｜訂單保留中"
        sub_title_1 = "Please complete transfer within 72 hours.｜請於72小時內完成付款以保留商品庫存。"
        
        # 🌟 THE EXPIRATION GUARD PASS
        # Immediately check if the un-finalized bank transfer hold has already expired!
        if proforma_invoice.inventory_hold_expiry and timezone.now() > proforma_invoice.inventory_hold_expiry:
            # Inject a clear banner notice message via Django's messaging framework
            messages.error(
                request, 
                "This inventory reservation hold has expired. The items have been returned to stock."
                "｜該筆訂單保留期已屆滿失效，庫存商品已被系統釋出。請重新將商品加入購物車結帳。 "
            )
            
            # 🔒 CLEAN SESSIONS UPON LAPSING FOR MAXIMUM INTEGRITY
            request.session.pop("offer_applied", None)
            request.session.pop("applied_voucher", None)
            request.session.modified = True
            
            # Safely re-route them back to the active shopping bag view node
            return redirect("cart")

        try:
            order = Order.objects.get(order_number=order_number, is_ordered=False)

            # Double check the order instance itself just in case statuses were updated by admin actions
            if order.order_status == 'Cancelled':
                messages.warning(request, "此訂單已被取消。｜This order hold has been cancelled.")
                return redirect("cart")
                     
            db_products = OrderProduct.objects.filter(order=order)
            
            for prod in db_products:
                ordered_products.append({
                    'product_variation': prod.product_variation,
                    'quantity': prod.quantity,
                    'formatted_price': format_accounting_currency(prod.product_price, cny_symbol, False),
                    'formatted_subtotal': format_accounting_currency(prod.get_subtotal(), cny_symbol, False)
                })
            
            base_product_total = order.product_total
            base_shipping_cost = order.shipping_cost
            base_discount = order.discount
            base_voucher = order.voucher_applied
            base_total_due = order.total_due

        except Order.DoesNotExist:
            return redirect("cart")
    else:
        main_title = "Payment Complete｜訂單完成"
        sub_title_1 = "Thank You for Your Support!｜感謝您對我們的支持！"
    
        try:
            order = Order.objects.get(order_number=order_number, is_ordered=True)
            db_products = OrderProduct.objects.filter(order=order)
            
            for prod in db_products:
                ordered_products.append({
                    'product_variation': prod.product_variation,
                    'quantity': prod.quantity,
                    'formatted_price': format_accounting_currency(prod.product_price, cny_symbol, False),
                    'formatted_subtotal': format_accounting_currency(prod.get_subtotal(), cny_symbol, False)
                })
                
            # ─────────────────────────────────────────────────────────────
            # 🔒 HARDENED PAYMENT TRANSACTION LOOKUP ENGINE
            # ─────────────────────────────────────────────────────────────
            if transaction_id:
                payment = Payment.objects.filter(payment_id=transaction_id).first()
                
            # 💡 FAIL-SAFE 1: If transaction_id was missing or the webhook was slow,
            # lookup using the locked Proforma Invoice relationship (100% Reliable)
            if not payment and proforma_invoice:
                payment = Payment.objects.filter(invoice=proforma_invoice).first()
                
            # 💡 FAIL-SAFE 2: If it's still missing, lookup using the confirmed Order row
            if not payment and order:
                payment = Payment.objects.filter(order_id=order.order_number).first()
                
            # 💡 FAIL-SAFE 3: Memory-Mock object fallback. If the PayPal webhook is heavily 
            # delayed, build a temporary mock object using invoice parameters so the 
            # frontend template can still render the currency boxes cleanly without crashing!
            if not payment:
                print(f"⚠️ [Webhook Lag caught] Payment row missing for invoice {order_number}. Building secure runtime proxy fallback.")
                from types import SimpleNamespace
                payment = SimpleNamespace(
                    currency=proforma_invoice.currency_code or "USD",
                    amount_paid=proforma_invoice.total_due_foreign,
                    status="Pending"
                )

            print("🚀 Final resolved payment object context parameter: ", payment)
            
            base_product_total = order.product_total
            base_shipping_cost = order.shipping_cost
            base_discount = order.discount
            base_voucher = order.voucher_applied
            base_total_due = order.total_due
                
        except Order.DoesNotExist:
            # Fallback to proforma values if the payment callback processes slower than user redirects
            base_product_total = proforma_invoice.cart_total
            base_shipping_cost = proforma_invoice.shipping_cost
            base_discount = proforma_invoice.discount
            base_voucher = proforma_invoice.voucher_applied
            base_total_due = proforma_invoice.total_due
    
    target_source = order if order else proforma_invoice
    
    has_self_voucher = False

    if order:
        has_self_voucher = order.items.filter(
            product_variation__product__is_voucher=True
        ).exists() and (not order.recipient_email or order.recipient_email.strip().lower() == order.email.strip().lower())
        
        raw_db_shipping_fx = Decimal(str(target_source.shipping_cost_foreign))
        raw_db_discount_fx = Decimal(str(target_source.discount_foreign))
        raw_db_voucher_fx = Decimal(str(target_source.voucher_applied_foreign))
    else:
        raw_db_shipping_fx = Decimal(str(target_source.shipping_cost_amount_foreign))
        raw_db_discount_fx = Decimal(str(target_source.discount_amount_foreign))
        raw_db_voucher_fx = Decimal(str(target_source.applied_voucher_amount_foreign))
    
    raw_db_payable_fx = Decimal(str(target_source.total_due_foreign))
    raw_db_subtotal_fx = raw_db_payable_fx + raw_db_discount_fx + raw_db_voucher_fx - raw_db_shipping_fx
    
    context = {
        "main_title": main_title, 
        "sub_title_1": sub_title_1, 
        "has_self_voucher": has_self_voucher,
        "page_title": "訂單完成｜Order Complete",
        "bread_crumb_1": "首頁｜Home",
        "bread_crumb_2": "訂單完成｜Order Complete",
        "bread_crumb_1_url": "/",
        "bread_crumb_2_url": request.path,

        "proforma_invoice": proforma_invoice, 
        "order": order,
        "total_order_items_quantity": order.get_total_items_count(),
        "ordered_products": ordered_products,
        "transaction_id": transaction_id, 
        "payment": payment, 
        "is_bank_transfer": is_bank_transfer,
        "foreign_currency_code": foreign_currency_code,

        "cny_product_total": format_accounting_currency(base_product_total, cny_symbol, False),
        "cny_shipping_cost": format_accounting_currency(base_shipping_cost, cny_symbol, False),
        "cny_discount": format_accounting_currency(-base_discount if base_discount > 0 else 0, cny_symbol, False),
        "cny_voucher": format_accounting_currency(-base_voucher if base_voucher > 0 else 0, cny_symbol, False),
        "cny_total_due": format_accounting_currency(base_total_due, cny_symbol, False),
        
        "is_integer": is_integer,
        "foreign_product_total": format_accounting_currency(raw_db_subtotal_fx, foreign_currency_symbol, is_integer),
        "foreign_shipping_cost": format_accounting_currency(raw_db_shipping_fx, foreign_currency_symbol, is_integer),
        "foreign_discount": format_accounting_currency(-raw_db_discount_fx if raw_db_discount_fx > 0 else 0, foreign_currency_symbol, is_integer),
        "foreign_voucher": format_accounting_currency(-raw_db_voucher_fx if raw_db_voucher_fx > 0 else 0, foreign_currency_symbol, is_integer),
        "foreign_total_due": format_accounting_currency(raw_db_payable_fx, foreign_currency_symbol, is_integer),

        "bank_account": settings.XINDENG_BANK_ACCOUNTS.get(foreign_currency_code, {})
    }

    # 🔒 CLEAN SESSIONS IF RETRIEVED SAFELY
    if "offer_applied" in request.session or "applied_voucher" in request.session:
        request.session.pop("offer_applied", None)
        request.session.pop("applied_voucher", None)
        request.session.modified = True

    return render(request, "orders/order_complete.html", context)


@login_required(login_url='login')
@require_POST
def complete_zero_due_voucher_order(request):
    proforma_invoice_number = request.GET.get("invoice")
    created_vouchers = []
    
    try:
        with transaction.atomic():
            # 1. Pessimistic row-lock capture on active ProformaInvoice context
            proforma_order = ProformaInvoice.objects.select_for_update().get(
                proforma_order_number=proforma_invoice_number, 
                user=request.user, 
                is_ordered=False
            )
            
            if proforma_order.total_due > 0:
                return JsonResponse({"error": "Gateway capture required for pending balances."}, status=400)
            
            active_cart = proforma_order.cart
            cart_items = CartItem.objects.filter(cart=active_cart, is_active=True)
            
            # 2. 🎯 FINAL LAST-SECOND RACE CONDITION PROTECTION BLOCK
            for item in cart_items:
                variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)
                if variation.stock < item.quantity:
                    raise ValueError(f"Race condition stock failure caught for {variation}")

            # 3. Process voucher deductions instantly if applied to cart session.
            # Unit 3: the old "failsafe" that substituted the proforma's
            # voucher_applied when the session was empty is removed — that
            # substitution masks exactly the drift this guard is meant to
            # catch (session was cleared or rotated between checkout and
            # capture, so the proforma's figure is no longer backed by locks).
            voucher_session = request.session.get("applied_voucher", {})
            voucher_to_spend = Decimal(
                str(voucher_session.get("applied_voucher_amount", "0")).replace(",", "")
            )

            voucher_changes = []
            if voucher_to_spend > 0:
                assert_session_voucher_drift_free(
                    request.user,
                    request.session.session_key or "",
                    voucher_to_spend,
                    Decimal(str(proforma_order.voucher_applied)),
                )
                session_key = request.session.session_key or ""
                voucher_changes = execute_atomic_voucher_deduction(request.user, session_key, voucher_to_spend)

            # Mark-off coupons/promotions if applicable.
            # A ValidationError propagates out of the atomic block (rolling
            # it back — importantly, undoing the voucher deductions done
            # above by execute_atomic_voucher_deduction) and is caught by
            # the dedicated `except ValidationError` clause below.
            offer_session = request.session.get("offer_applied", {})
            offer_code = offer_session.get("offer_code")
            if offer_code:
                mark_off_perk_at_checkout(
                    request.user, offer_code,
                    session_key=request.session.session_key or "",
                )

            # 4. Safely get or create the order on the fly (Matching PayPal layout defaults)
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
                    "offer_code": (offer_code or "").strip().upper(),
                    "product_total": proforma_order.cart_total,
                    "shipping_cost": proforma_order.shipping_cost,
                    "discount": proforma_order.discount,
                    "tax": proforma_order.tax,
                    "voucher_applied": proforma_order.voucher_applied,
                    "total_due": Decimal("0.00"),
                    "product_total_foreign": proforma_order.cart_total_foreign,
                    "shipping_cost_foreign": proforma_order.shipping_cost_amount_foreign,
                    "discount_foreign": proforma_order.discount_amount_foreign,
                    "tax_foreign": proforma_order.tax_amount_foreign,
                    "voucher_applied_foreign": proforma_order.applied_voucher_amount_foreign,
                    "total_due_foreign": Decimal("0.00"),
                    "locked_exchange_rate": proforma_order.locked_exchange_rate,
                    "currency_code": proforma_order.currency_code,
                    "is_ordered": False,
                    "order_status": "Processing"
                }
            )
            
            order.recipient_email = proforma_order.recipient_email
            order.gift_message = proforma_order.gift_message

            # 5. 🎯 LOG DEDUCTION ENTRIES FOR POTENTIAL CANCELLATION REFUNDS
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
            # Create permanent local Payment ledger record
            transaction_id = f"VUCH_SETTLED_{order.order_number}_{int(timezone.now().timestamp())}"
            payment = Payment.objects.create(
                user=request.user,
                invoice=proforma_order,
                order_id=f"VUCH_{order.order_number}",
                payment_id=transaction_id,
                payment_method='Voucher Balance',
                amount_paid=proforma_order.voucher_applied,
                currency=proforma_order.currency_code.upper().strip(),
                exchange_rate=proforma_order.locked_exchange_rate,
                cny_equivalent=proforma_order.voucher_applied,
                status="Completed"
            )
            
            order.payment = payment
            order.is_ordered = True
            order.ordered_at = timezone.now()
            order.save()

            if active_cart is not None:
                active_cart.finalized_at = timezone.now()
                active_cart.finalized_by_session = (
                    request.session.session_key or ""
                )
                active_cart.save(update_fields=[
                    'finalized_at', 'finalized_by_session',
                ])

            # Relocate items securely over to structural OrderProduct tables
            for item in cart_items:
                variation = ProductVariation.objects.select_for_update().get(id=item.product_variation.id)
                order_prod = OrderProduct.objects.create(
                    order=order,
                    payment=payment,
                    user=request.user,
                    product=variation.product,
                    product_variation=variation,
                    quantity=item.quantity,
                    product_price=variation.price,
                    ordered=True,
                    fulfilled_by=variation.product.creator,
                    fulfillment_started_at=timezone.now(),
                    sold_at=timezone.now(),
                )
                
                if not variation.is_instant_eproduct:
                    variation.stock -= item.quantity
                    variation.save(update_fields=['stock'])
                
                # E-Voucher Product Asset Management Generation Pipelines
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
                            reg_link = request.build_absolute_uri(reverse('claim_voucher_url', args=[str(voucher.id)]))
                            transaction.on_commit(lambda v_id=voucher.id, link=reg_link: send_gift_voucher_email_task.delay(v_id, link))
                        created_vouchers.append(voucher)
                    order_prod.is_dispatched = True
                    order_prod.dispatched_at = timezone.now()
                    order_prod.save(update_fields=['is_dispatched', 'dispatched_at'])
                
                elif getattr(variation.product, 'is_digital', False) and getattr(variation.product, 'digital_fulfillment_type', 'INSTANT') == 'INSTANT':
                    from orders.utils import issue_download_token
                    issue_download_token(order_prod)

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

            # After handling individual lines, automatically evaluate final status
            order.update_fulfillment_status()
            order.save(update_fields=['order_status'])
            
            proforma_order.is_ordered = True
            if active_cart:
                active_cart.cartitem_set.all().delete()
                CheckoutInfo.objects.filter(cart=active_cart).delete()
            proforma_order.cart = None
            proforma_order.save()

            # Clear completed configuration caches from user session matrix
            for session_key in ["applied_voucher", "offer_applied", "shipping_data", "active_proforma_id"]:
                request.session.pop(session_key, None)
                
            accessible = request.session.get("accessible_receipts", [])
            if proforma_invoice_number not in accessible:
                accessible.append(proforma_invoice_number)
            request.session["accessible_receipts"] = accessible
            request.session.save()

            # 🚀 MASTER SUCCESS SIGNAL: Trigger asynchronous confirmation receipt email
            transaction.on_commit(lambda: send_order_confirmation_email_task.delay(order.order_number))
            
            return JsonResponse({"status": "SUCCESS", "transaction_id": payment.payment_id, "order_number": proforma_invoice_number}, status=200)

    except VoucherBalanceError as voucher_err:
        # execute_atomic_voucher_deduction raises this when the user's
        # voucher pool can't cover the deduction — a wallet problem, not
        # a stock problem. Distinct from STOCK_CONFLICT because the
        # customer instruction differs (check your wallet vs. check
        # availability) and from OFFER_CONFLICT because the cause is
        # unrelated to the offer code.
        logger.warning(
            "Zero-due voucher checkout: VOUCHER_BALANCE_CONFLICT for "
            "invoice %s. Error: %s",
            proforma_invoice_number, voucher_err,
        )
        return JsonResponse({
            "status": "VOUCHER_BALANCE_CONFLICT",
            "title": "Insufficient Voucher Balance｜現金券餘額不足",
            "text": (
                "Your voucher balance no longer covers this order. "
                "This can happen if another tab used the same balance "
                "between checkout and confirmation. Please review your "
                "wallet and try again.<br>"
                "您的現金券餘額已不足以支付此訂單。"
                "這通常是因為同一帳戶的另一個結帳視窗同時使用了該餘額。"
                "請檢查您的錢包後重試。"
            ),
        }, status=200)

    except VoucherDriftError as drift_err:
        # The session's voucher figure no longer agrees with the proforma,
        # or this session no longer holds the locks. No external charge
        # happens on this path, so no transaction_id — the customer can
        # safely return to cart and re-apply.
        logger.warning(
            "Zero-due voucher checkout: VOUCHER_DRIFT_CONFLICT for "
            "invoice %s. Error: %s",
            proforma_invoice_number, drift_err,
        )
        return JsonResponse({
            "status": "VOUCHER_DRIFT_CONFLICT",
            "title": "Cart Superseded｜購物車已被取代",
            "text": (
                "The voucher amount on this order is no longer valid — "
                "another cart has claimed the voucher balance. Please "
                "return to your cart and re-apply the voucher.<br>"
                "此訂單的現金券金額已失效——另一個購物車已佔用該現金券"
                "餘額。請返回購物車並重新套用現金券。"
            ),
        }, status=200)

    except ValidationError as perk_err:
        # Perk max_uses was consumed between apply_offer and capture.
        # The atomic block rolled back — the voucher deductions done by
        # execute_atomic_voucher_deduction above are undone, no Order
        # row was created, and the customer's wallet is intact.
        #
        # No external charge has happened on this path (the view settles
        # from voucher balance only), so the response carries no
        # transaction_id.
        logger.warning(
            "Zero-due voucher checkout: OFFER_CONFLICT for invoice %s. "
            "Error: %s",
            proforma_invoice_number, perk_err,
        )
        return JsonResponse({
            "status": "OFFER_CONFLICT",
            "title": "Offer Code Unavailable｜優惠碼已失效",
            "text": (
                "The offer code on this order is no longer valid. "
                "Please remove it and try again, or contact support "
                "if you believe this is an error.<br>"
                "此訂單套用的優惠碼已失效，請移除後重試，或聯繫客服以協助處理。"
            ),
        }, status=200)

    except ValueError as stock_err:
        # Now this clause catches only genuine stock failures — the
        # "Race condition stock failure" raise and any other ValueError
        # from the body. Voucher-balance failures are handled above.
        logger.critical(f"⚠ VOUCHER CHECKOUT STOCK EXCEPTION: Invoice {proforma_invoice_number}. Error: {str(stock_err)}")
        return JsonResponse({
            "status": "STOCK_CONFLICT",
            "error": "Payment verified via voucher balances, but an item ran out of stock. Customer service will resolve your balances shortly.",
            "order_number": proforma_invoice_number,
            "transaction_id": f"ERR_{proforma_invoice_number}"
        }, status=200)

    except Exception as e:
        logger.exception(f"💥 Voucher Settlement Fatal Exception Trace: {str(e)}")
        return JsonResponse({"error": "Internal database serialization error"}, status=500)


def view_order_pdf(request, order_id):
    # 1. Call your ReportLab function
    buffer = generate_order_confirmation_pdf(order_id)
    
    # 2. IMPORTANT: Move the pointer to the start of the buffer
    buffer.seek(0)
    
    # 3. Return as a PDF response
    return FileResponse(
        buffer, 
        as_attachment=False, # False opens it in the browser tab
        filename=f'order_{order_id}.pdf',
        content_type='application/pdf'
    )


def download_invoice_pdf_view(request, order_id):
    """
    🔒 DUAL-AUTHORIZATION SECURE INVOICE STREAM
    Surgically validates authorization across both authenticated members and verified guest sessions,
    then streams the raw generated ReportLab PDF bytes safely to the browser.
    """
    # 1. Fetch the target order by its unique number string
    order = get_object_or_404(Order, order_number=order_id)
    
    # 2. EVALUATION GATEPASS MATRIX
    is_authorized = False
    
    # Pathway A: The request comes from an authenticated member who owns the transaction record
    if request.user.is_authenticated:
        if order.user == request.user:
            is_authorized = True
            
    # Pathway B: The request comes from an unauthenticated guest user
    else:
        # Pull your secure cached verification parameters out of their signed session vault
        session_order_num = request.session.get('verified_guest_order')
        session_email = request.session.get('verified_guest_email')
        
        # The guest is authorized ONLY if their session tokens perfectly match this specific order instance
        if session_order_num == order.order_number and session_email and session_email.lower() == order.email.lower():
            is_authorized = True

    # 3. SECURITY GUARD FORCING ACCESS BLOCK ON FAILURES
    if not is_authorized:
        # Throws a clean, secure 403 Forbidden exception to prevent fishing attacks
        raise PermissionDenied("Unauthorized access to this receipt pass. / 您無權查看此單據。")
    
    # 4. STREAM GENERATED REPORTLAB PDF BUFFER
    try:
        # Call your existing optimized ReportLab function block
        pdf_buffer = generate_order_confirmation_pdf(order.order_number)
        
        # Build the safe HTTP file container output passing binary descriptors
        response = HttpResponse(pdf_buffer.getvalue(), content_type='application/pdf')
        
        # 'attachment;' forces a direct file save download layout pass
        response['Content-Disposition'] = f'attachment; filename="Invoice_{order.order_number}.pdf"'
        
        return response
    except Exception as pdf_err:
        print(f"❌ PDF Engine download failure exception: {str(pdf_err)}")
        raise Http404("Could not generate statement invoice asset at this time. / 無法生成水單檔案。")


@require_http_methods(["GET", "POST"])
def guest_order_verify(request):
    """
    🔒 SECURE GUEST ROUTER ENGINE (V2)
    Validates tracking lookups, surfaces contextual SweetAlert historical data flags,
    and maintains live conversational trails for persistent customer interactions.
    """
    order = None
    trigger_swal = None

    if request.method == "POST" and "order_number" in request.POST:
        order_number = request.POST.get("order_number", "").strip()
        guest_email = request.POST.get("guest_email", "").strip()

        try:
            order = Order.objects.get(order_number=order_number, email__iexact=guest_email)
            
            # Persist safe verification state tracking metrics inside session cookies
            request.session['verified_guest_order'] = order.order_number
            request.session['verified_guest_email'] = guest_email
            request.session.modified = True
            
            # 🌟 CORE LOOKUP INTERCEPT GATEWAY: If the order is dead, prepare an info modal trigger
            if order.order_status in ['Cancelled', 'Refunding', 'Refunded']:
                status_mapping = {
                    'Cancelled': 'Cancelled｜訂單已取消',
                    'Refunding': 'Refund Processing｜退款處理中',
                    'Refunded': 'Fully Refunded｜退款已完成'
                }
                desc_mapping = {
                    'Cancelled': 'This purchase was cancelled. Our finance operations desk is organizing your repayment file.',
                    'Refunding': 'Your refund stream is being cleared via PayPal. Funds should reflect inside your source account shortly.',
                    'Refunded': 'Transaction lifecycle complete. The financial balance has been fully returned to your payment avenue.'
                }
                
                trigger_swal = {
                    "status": order.order_status,
                    "title": status_mapping.get(order.order_status, "Order Update"),
                    "html": f"{desc_mapping.get(order.order_status)}<br><small class=\"font-mono opacity-50\">Last Updated: {order.updated_at.strftime('%Y-%m-%d %H:%M')}</small>",
                    "icon": "info" if order.order_status == 'Refunding' else "success"
                }
                
        except Order.DoesNotExist:
            messages.error(request, "Invalid order metrics pattern. Check your receipt parameters. / 訂單資訊驗證失敗，請重新核對。")
            return redirect('contact')

    elif request.method == "POST" and "message_content" in request.POST:
        session_order_num = request.session.get('verified_guest_order')
        session_email = request.session.get('verified_guest_email')

        if not session_order_num:
            messages.error(request, "Session expired. Re-authenticate your token layout.｜連線逾時，請重新驗證。")
            return redirect('contact')

        order = get_object_or_404(Order, order_number=session_order_num, email__iexact=session_email)
        message_content = request.POST.get("message_content", "").strip()

        if message_content:
            inquiry = OrderInquiry.objects.create(
                order=order,
                message_content=message_content,
                is_from_staff=False,
                staff_user=None
            )
            
            # Fire Celery task to notify store admins
            send_inquiry_notification_email_task.delay(inquiry.id)

            # 🚀 STANDARD DIRECT SWAP INTERCEPT GATE (Matches your work pattern)
            if request.headers.get("HX-Request"):
                sanitized_message = inquiry.message_content.replace('<', '&lt;').replace('>', '&gt;').replace('\n', '<br>')
                current_time_str = timezone.now().strftime('%Y-%m-%d %H:%M')

                # Return ONLY the plain chat bubble. HTMX appends it right to the target container automatically.
                html_response = f"""
                <div class="chat chat-end animate-fade-in">
                    <div class="chat-header text-[10px] opacity-50 font-sans tracking-wide mb-1 select-none">
                        <span>Buyer / 顧客留言</span>
                        <time class="ml-1 font-mono text-[9px]">{current_time_str}</time>
                    </div>
                    <div class="chat-bubble text-xs leading-relaxed font-sans max-w-[85%] sm:max-w-[70%] rounded-2xl p-3 shadow-xs bg-neutral text-neutral-content">
                        {sanitized_message}
                    </div>
                </div>
                """
                return HttpResponse(html_response)

            # Standard browser reload fallback router
            messages.success(request, "Inquiry dispatched safely to the care team.｜您的留言已成功送出！")
            return redirect('guest_order_verify')

    else:
        # standard GET requests fallback sequence processing
        session_order_num = request.session.get('verified_guest_order')
        session_email = request.session.get('verified_guest_email')

        if session_order_num and session_email:
            order = get_object_or_404(Order, order_number=session_order_num, email__iexact=session_email)
        else:
            return redirect('contact')

    context = {
        "order": order,
        # Convert dictionary parameter context cleanly to safe inline JSON text layout indicators
        "trigger_swal_json": json.dumps(trigger_swal) if trigger_swal else None
    }
    return render(request, "orders/guest_order_detail.html", context)


def process_order_cancellation(request, order_number):
    """
    Multi-Tier Billing Reconciliation & Dispatch Engine.
    Manages complex split-payment returns, currency checking, and multi-route email queuing.
    [Part 1 of 5: Security Clearance & Validation Handshakes]
    """

    # 🌟 Direct lookup by token alone to protect casual guest routing visibility
    order = get_object_or_404(Order, order_number=order_number)
    refund_type = request.GET.get('refund_type', 'cash')

    # =========================================================================
    # 🔒 BILINGUAL DUAL-AUTHORIZATION GATEKEEPER PASS (Section C-b)
    # =========================================================================
    is_authorized = False
    if request.user.is_authenticated:
        if order.user == request.user:
            is_authorized = True
    else:
        # Fallback check against anonymous verified session keys stored during tracking lookup
        session_order_num = request.session.get('verified_guest_order')
        session_email = request.session.get('verified_guest_email')
        if session_order_num == order.order_number and session_email and session_email.lower() == order.email.lower():
            is_authorized = True

    # 🌟 FIXED: Intercept mismatched validation handshakes for fetch pipelines immediately
    if not is_authorized:
        if request.headers.get('Content-Type') == 'application/json' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({
                "status": "UNAUTHORIZED", 
                "error": "Verification required. Session credentials invalid. / 驗證失效，請重新登入。"
            }, status=403)
        
        # Fallback security track for standard structural HTML link redirects
        messages.error(request, "Verification required. Session credentials invalid. / 驗證失效，請提供正確的下單信箱。")
        return redirect('home')

    # =========================================================================
    # 📝 EXECUTE SYSTEM ELIGIBILITY AUDIT & FEE HARVEST (Section C-c / C-d)
    # =========================================================================
    # Hold_Pending orders are UNPAID bank-transfer holds: nothing has been
    # settled, no PayPal capture, no payout, no fee. The discount > 0 gate
    # in evaluate_cancellation_details exists for PAID orders (where a
    # platform/artisan-funded discount has settlement implications), and
    # does not apply here. Run the eligibility gate only for non-hold
    # orders; the Hold_Pending branch below does its own gating.
    #
    # Without this guard, a Hold_Pending order with ANY applied perk
    # (discount > 0) was refused at the eligibility gate before the
    # Hold_Pending branch ran — so the manual "Cancel Hold" button was
    # unreachable for exactly the orders that need reverse_perk_usage_at_
    # cancellation. check_and_expire_hold (72h expiry) still reverses on
    # the automatic path, but the manual cancel must work too.
    _is_unpaid_hold = (order.order_status == 'Hold_Pending' and not order.is_ordered)

    if not _is_unpaid_hold:
        is_eligible, total_cancellation_fee, audit_message = order.evaluate_cancellation_details()
        if not is_eligible:
            if request.headers.get('Content-Type') == 'application/json':
                return JsonResponse({"status": "INELIGIBLE", "error": audit_message}, status=400)
            messages.error(request, audit_message)
            return redirect('dashboard', subpage='orders') if request.user.is_authenticated else redirect('contact')
    else:
        # Hold_Pending: no fee, no eligibility gate. The branch below
        # restores stock, restores voucher, reverses perk, and marks
        # Cancelled.
        total_cancellation_fee = decimal.Decimal('0.00')

    # Enforce hard model constraints: Full voucher check completely overrides choices
    # paid_entirely_by_voucher = (order.voucher_applied >= order.total_due)
    # if paid_entirely_by_voucher:
    #     refund_type = 'voucher'

    user_is_member = order.user is not None
    # =========================================================================
    # 🛑 SPECIAL CASE: UNPAID BANK HOLD (Hold_Pending)
    # =========================================================================
    if _is_unpaid_hold:
        try:
            with transaction.atomic():
                order = Order.objects.select_for_update().get(id=order.id)
                
                # 1. Restore physical inventory
                for item in order.items.all():
                    if item.product_variation and not item.product_variation.is_instant_eproduct:
                        variation = item.product_variation
                        variation.stock += item.quantity
                        variation.save(update_fields=['stock'])

                # 2. Restore voucher balance (ONLY what was applied)
                if order.voucher_applied > 0:
                    usage_rows = OrderVoucherUsage.objects.filter(order=order).select_related('voucher')
                    for usage in usage_rows:
                        voucher = usage.voucher
                        voucher.balance += usage.amount_deducted
                        voucher.is_used = False
                        
                        # 🌟 THE FIX: Clear the lock state so the abandoned ghost 
                        # doesn't hold funds hostage.
                        voucher.is_locked = False
                        voucher.locked_at = None
                        voucher.locked_by_session = None
                        voucher.locked_amount = Decimal('0.00')
                        voucher.last_touched_at = None
                        
                        voucher.save(update_fields=[
                            'balance', 'is_used', 'is_locked', 'locked_at', 
                            'locked_by_session', 'locked_amount', 'last_touched_at'
                        ])
                        _record_voucher_ledger(voucher, usage.amount_deducted, 'REFUND_RESTORE', reference_order=order)

                # 2b. Reverse perk usage. place_order's bank-transfer path
                # called mark_off_perk_at_checkout inside its atomic block,
                # so the PerkUsage row is consumed and Perk.uses_count is
                # incremented even though the order is only Hold_Pending.
                # Cancelling the hold without reversing leaks the quota
                # permanently: check_and_expire_hold's scheduled task exits
                # early on order_status == 'Cancelled' (its guard) before
                # STEP D, so the expiry path cannot reverse it later.
                #
                # Best-effort: a missing offer_code (None/empty) is a no-op
                # inside reverse_perk_usage_at_cancellation. Do not let a
                # reversal failure abort the cancellation — wrap in its own
                # try/except and log, matching check_and_expire_hold's
                # STEP D pattern.
                try:
                    from .utils import reverse_perk_usage_at_cancellation
                    perk_rollback_message = reverse_perk_usage_at_cancellation(order)
                    logger.info(f"🎁 Promo Perk Engine (hold cancel): {perk_rollback_message}")
                except Exception as perk_err:
                    logger.error(f"❌ Failed to reverse perk usage on hold cancel: {str(perk_err)}")

                # 3. Mark order as cancelled
                order.order_status = 'Cancelled'
                order.save(update_fields=['order_status'])

                # 4. 🌟 CRITICAL: Clear the ProformaInvoice hold so the dashboard badge clears!
                ProformaInvoice.objects.filter(proforma_order_number=order.order_number).update(
                    is_ordered=True, 
                    order_settled=True 
                )

                # 5. Queue the notification email
                from .tasks import send_bank_hold_cancelled_email_task
                transaction.on_commit(lambda: send_bank_hold_cancelled_email_task.delay(order.id))

            # Return successful JSON for the frontend
            if request.headers.get('Content-Type') == 'application/json' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                response = JsonResponse({"status": "SUCCESS", "message": "Hold cancelled successfully."}, status=200)
                response['HX-Trigger'] = json.dumps({"refreshDashboardCounters": True})
                return response

            messages.success(request, "Order hold cancelled. Inventory and vouchers released.｜訂單保留已取消，庫存與禮品券已釋出。")
            return redirect('dashboard', subpage='orders') if request.user.is_authenticated else redirect('home')

        except Exception as e:
            logger.exception(f"💥 Hold Cancellation Exception: {str(e)}")
            if request.headers.get('Content-Type') == 'application/json':
                return JsonResponse({"status": "SERVER_ERROR", "error": str(e)}, status=500)
            messages.error(request, f"System Error: {str(e)}")
            return redirect('dashboard', subpage='orders')

    # =========================================================================
    # ⚡ BEGIN ATOMIC DATABASE TRANSACTION MATRIX (Section C-e)
    # =========================================================================
    try:
        with transaction.atomic():
            # Re-fetch for update to prevent racing transaction conditions across execution threads
            order = Order.objects.select_for_update().get(id=order.id)
            
            # Update order tracking milestones cleanly before committing down to accounting splits
            order.order_status = 'Refunding'
            order.updated_at = timezone.now()

            # 📦 Restock physical inventory item variations safely (Section C-e)
            for item in order.items.all():
                if item.product_variation:
                    variation = item.product_variation
                    
                    # ── # C-e Override Rule: Infinite assets / Token Revocation Engine ──────────────────
                    if variation.is_instant_eproduct:
                        # Locate and securely deactivate all generated secure download link passes
                        active_tokens = DigitalDownloadToken.objects.filter(order_product=item, is_active=True)
                        if active_tokens.exists():
                            active_tokens.update(is_active=False)
                    else:
                        # Physical and voucher stock levels increment back safely
                        variation.stock += item.quantity
                        variation.save(update_fields=['stock'])

            # Initialize accounting pools and conversion parameters (CNY base)
            voucher_refund_pool = order.voucher_applied
            cash_refund_pool = order.total_due - order.voucher_applied
            exchange_rate = order.locked_exchange_rate if hasattr(order, 'locked_exchange_rate') else decimal.Decimal('1.0000')
            currency = order.currency_code if order.currency_code else "HKD"
            
            voucher_refund_log = ""
            reimbursement_voucher = None
            is_gift_voucher_revocation_required = False

            if refund_type == 'voucher':
                # (i-b / ii-a / iii): ALL Voucher Refund
                # The total refundable amount is the sum of the voucher applied 
                # AND the cash paid (which is stored in total_due).
                total_paid_cny = order.voucher_applied + order.total_due
                net_refund = max(decimal.Decimal('0.00'), total_paid_cny - total_cancellation_fee)
                
                # 1. Restore original vouchers
                usage_rows = OrderVoucherUsage.objects.filter(order=order).select_related('voucher').order_by('created_at')
                remaining_to_restore = net_refund
                restored_to_existing = False

                for usage in usage_rows:
                    if remaining_to_restore <= 0:
                        break
                    restore_this = min(usage.amount_deducted, remaining_to_restore)
                    original_voucher = usage.voucher

                    original_voucher.balance += restore_this
                    original_voucher.is_used = False
                    original_voucher.save(update_fields=['balance', 'is_used'])
                    _record_voucher_ledger(original_voucher, restore_this, 'REFUND_RESTORE', reference_order=order)
                    
                    remaining_to_restore -= restore_this
                    restored_to_existing = True

                # 2. If cash was paid, issue a NEW voucher for the remaining cash portion
                if remaining_to_restore > 0:
                    reimbursement_voucher = CustomerVoucher.objects.create(
                        value=remaining_to_restore,
                        balance=remaining_to_restore,
                        purchaser_email=order.email,
                        registered_email=order.email.lower() if user_is_member else None,
                        owner=order.user if user_is_member else None,
                        is_claimed=True if user_is_member else False,
                        is_used=False,
                        is_locked=False,
                        locked_at=None,
                        locked_by_session=None,
                        refunded_from_order=order,
                        source='REFUND',
                    )
                    _record_voucher_ledger(reimbursement_voucher, remaining_to_restore, 'REFUND_NEW', reference_order=order)
                    voucher_refund_log = f" [Voucher Refund]: Issued replacement voucher CNY {remaining_to_restore:.2f}."
                elif restored_to_existing:
                    voucher_refund_log = f" [Voucher Restore]: Restored CNY {net_refund:.2f} to original voucher(s)."

                # Gift voucher revocation logic...
                buyer_email_clean = (order.email or "").strip().lower()
                recipient_email_clean = (order.recipient_email or "").strip().lower()
                is_gift_voucher_revocation_required = bool(
                    recipient_email_clean and buyer_email_clean != recipient_email_clean
                )

            else: # refund_type == 'cash'
                # (i-a / ii-b): Refund to Original Methods (Cash + Voucher)
                
                # 1. Deduct fee from voucher first, then cash
                fee_balance_to_deduct = total_cancellation_fee
                net_voucher_restored = decimal.Decimal('0.00')
                
                if voucher_refund_pool > 0:
                    if voucher_refund_pool >= fee_balance_to_deduct:
                        net_voucher_restored = voucher_refund_pool - fee_balance_to_deduct
                        fee_balance_to_deduct = decimal.Decimal('0.00')
                    else:
                        fee_balance_to_deduct -= voucher_refund_pool
                        net_voucher_restored = decimal.Decimal('0.00')

                if net_voucher_restored > 0:
                    usage_rows = OrderVoucherUsage.objects.filter(order=order).select_related('voucher').order_by('created_at')
                    remaining = net_voucher_restored
                    for usage in usage_rows:
                        if remaining <= 0:
                            break
                        restore_this = min(usage.amount_deducted, remaining)
                        original_voucher = usage.voucher
                        original_voucher.balance += restore_this
                        original_voucher.is_used = False
                        original_voucher.save(update_fields=['balance', 'is_used'])
                        _record_voucher_ledger(original_voucher, restore_this, 'REFUND_RESTORE', reference_order=order)
                        remaining -= restore_this
                    voucher_refund_log += f" [Voucher Restore]: Returned CNY {net_voucher_restored:.2f} to original voucher(s)."

                # 2. Apply transaction fee to the cash portion
                net_cash_pool_cny = max(decimal.Decimal('0.00'), cash_refund_pool - fee_balance_to_deduct)
                
                if net_cash_pool_cny > 0:
                    # Apply the admin fee (e.g., 5%) to the cash refund
                    admin_fee_rate = CANCELLATION_ADMIN_FEE_RATE
                    net_cash_refund_base = net_cash_pool_cny * (decimal.Decimal('1.00') - admin_fee_rate)
                    net_cash_refund_foreign = net_cash_refund_base * exchange_rate
                    
                    if currency.upper() in INTEGER_CURRENCIES:
                        net_cash_refund_foreign = net_cash_refund_foreign.quantize(decimal.Decimal('1'), rounding=decimal.ROUND_HALF_UP)
                        display_format = f"{net_cash_refund_foreign:.0f}"
                    else:
                        display_format = f"{net_cash_refund_foreign:.2f}"
                        
                    voucher_refund_log += f" [Cash Return Pool]: Configured path via {currency} {display_format}."
                else:
                    display_format = "0.00"
                    voucher_refund_log += f" [Cash Overrun]: Cancellation fee exceeded cash pool. Retained in full."

            # =========================================================================
            # 💾 COMMIT BALANCES TO PERMANENT INSTANCE FIELDS (Section C-f-Snapshot)
            # =========================================================================
            order.refund_type = refund_type.upper()
            order.user_classification = 'MEMBER' if user_is_member else 'GUEST'
            order.is_online_gateway = order.payment.payment_method in ['PayPal', 'Stripe'] if order.payment else True
            order.total_cancellation_fee_applied = total_cancellation_fee
            order.restored_voucher_pool_amount = voucher_refund_pool
            order.is_self_service_cancelled = True

            # 🌟 FIXED: THE DOUBLE-SPEND SHIELD RE-ALIGNMENT PATCH
            # Locate the originating ProformaInvoice row using the matching unique order number
            try:
                originating_proforma = ProformaInvoice.objects.select_for_update().get(
                    proforma_order_number=order.order_number
                )
                # Break the double-spend hold validation loops by flipping the settlement indicator flags
                originating_proforma.order_settled = True # Or flip is_ordered = False depending on your model choices layout
                originating_proforma.save(update_fields=['order_settled'])
                print(f"🔒 [Double-Spend Shield Cleared]: Settled Proforma hold reference tracking flags for Invoice #{order.order_number}")
            except ProformaInvoice.DoesNotExist:
                # If it was an instant PayPal checkout, no offline bank Proforma hold exists to clear
                pass

            if refund_type == 'voucher':
                order.net_cash_payout_amount_foreign = decimal.Decimal('0.00')
                print("order.net_cash_payout_amount_foreign: ", order.net_cash_payout_amount_foreign)
            else:
                order.net_cash_payout_amount_foreign = decimal.Decimal(display_format)

            # Bind newly issued voucher UUID records cleanly if available
            voucher_id_str = str(reimbursement_voucher.id) if reimbursement_voucher else None
            order.refund_voucher_id_str = voucher_id_str
            print("voucher_id_str: ", voucher_id_str)

            # Save the system alerts safely down to the logs
            timestamp_str = timezone.now().strftime('%Y-%m-%d %H:%M:%S')
            # Reverse perk usage. The evaluate_cancellation_details gate
            # above refuses orders with discount > 0 (the common case for
            # a perk-applied order reaching this branch), so in practice
            # this path rarely sees a perk-marked order. But staff-initiated
            # cancellations and any future path that bypasses the gate can
            # reach here with order.offer_code set — reverse defensively so
            # the quota does not leak. No-op if offer_code is empty.
            try:
                from .utils import reverse_perk_usage_at_cancellation
                perk_rollback_message = reverse_perk_usage_at_cancellation(order)
                logger.info(f"🎁 Promo Perk Engine (paid cancel): {perk_rollback_message}")
            except Exception as perk_err:
                logger.error(f"❌ Failed to reverse perk usage on paid cancel: {str(perk_err)}")
            order.order_status = 'Cancelled'
            order.delivery_note = f"{order.delivery_note or ''}\n\n[System Alert - {timestamp_str}]: Order cancelled via Web. Saved cancellation metrics successfully."
            
            # Atomic update of fields ensures maximum concurrent safety across execution pools
            order.save(update_fields=[
                'order_status', 'delivery_note', 'updated_at', 'refund_type',
                'user_classification', 'is_online_gateway', 'total_cancellation_fee_applied',
                'restored_voucher_pool_amount', 'net_cash_payout_amount_foreign',
                'refund_voucher_id_str', 'is_self_service_cancelled'
            ])

        # =========================================================================
        # 🎯 POST-COMMIT PARALLEL CELERY TASK ROUTING LINES (Section B / Email Versions)
        # =========================================================================
        voucher_id_str = str(reimbursement_voucher.id) if reimbursement_voucher else None
        is_online_gateway = order.payment.payment_method in ['PayPal', 'Stripe'] if order.payment else True

        # Pathway 1: Trigger Gift Voucher Revocation Notice to 3rd Party (g-iv)
        if is_gift_voucher_revocation_required:
            transaction.on_commit(lambda: send_gift_receiver_revocation_email_task.delay(
                order_id=order.id,
                recipient_email=order.recipient_email,
                revoked_tokens_log_str=str(order.order_number)
            ))

        # Pathway 2: Route Finalize workflows (g-i-ii / g-ii-ii / g-iii-i / g-iii-ii)
        if order.refund_type == 'VOUCHER':
            transaction.on_commit(lambda: send_cancellation_completion_email_task.delay(
                order_id=order.id,
                refund_type='voucher',
                user_type=order.user_classification.lower(),
                voucher_id_str=order.refund_voucher_id_str,
                net_amount_str=f"{order.total_due - order.total_cancellation_fee_applied:.2f}"
            ))
            messages.success(request, "Cancellation completed successfully! Your credit voucher has been generated. / 訂單取消已完成！全額購物金已簽發。")

        # Pathway 3: Route Initialize workflows (h-i-ii / h-ii-ii)
        else:
            transaction.on_commit(lambda: send_cancellation_initiation_email_task.delay(
                order_id=order.id,
                refund_type='cash',
                user_type=order.user_classification.lower(),
                is_online_gateway=order.is_online_gateway,
                currency_code=currency,
                net_cash_payout_str=f"{order.net_cash_payout_amount_foreign:.2f}" if currency.upper() not in ["JPY", "KRW", "TWD", "VND", "CLP"] else f"{order.net_cash_payout_amount_foreign:.0f}"
            ))
            messages.success(request, f"Order #{order.order_number} cancellation request received. / 訂單取消與退款申請已成功受理。")

        if request.headers.get('Content-Type') == 'application/json' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            response = JsonResponse({
                "status": "SUCCESS",
                "message": f"Order #{order.order_number} cancellation completed successfully. Face values restored."
            }, status=200)
            
            # Failsafe Over-The-Air signal dispatch
            response['HX-Trigger'] = json.dumps({"refreshDashboardCounters": True})
            return response 

        messages.success(request, f"Order #{order.order_number} cancellation request received. / 訂單取消與退款申請已成功受理。")
        return redirect('dashboard', subpage='orders') if request.user.is_authenticated else redirect('home')

    except Exception as e:
        logger.exception(f"💥 Cancellation Processing Exception: {str(e)}")
        if request.headers.get('Content-Type') == 'application/json':
            return JsonResponse({"status": "SERVER_ERROR", "error": str(e)}, status=500)
            
        messages.error(request, f"系統因核心業務邏輯異常已安全撤回交易: {str(e)}")
        return redirect('dashboard', subpage='orders') if request.user.is_authenticated else redirect('home')

