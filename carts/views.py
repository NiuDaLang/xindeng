# carts/views.py
from django.shortcuts import render, redirect, get_object_or_404
from store.models import ProductVariation
from .models import Cart, CartItem, ShippingCharge, CheckoutInfo, ProformaInvoice
from accounts.models import Address
from django.views.decorators.http import require_POST
from django.http import JsonResponse
from accounts.models import UserProductList
from django.shortcuts import get_object_or_404
from django.contrib.auth.decorators import login_required
from accounts.data import DESTINATIONS_GLOBAL, DESTINATIONS_GREATER_CHINA, DESTINATIONS_MAINLAND_CHINA, CURRENCIES, CURRENCY_SYMBOL
from core.currency import foreign_symbol
from core.policies import RATE_LOCK_HOURS, PERK_LOCK_MINUTES, ABANDONED_LOCK_MINUTES
from django.db import IntegrityError, transaction
from datetime import timedelta as _td

import json
import re
from sqids import Sqids
from store.models import Product
from reviews.models import Comment
from django.contrib.contenttypes.models import ContentType
from reviews.views import check_user_has_purchased_product
from django.views.decorators.cache import never_cache
from django.contrib.auth import get_user_model

from .utils import get_available_services, calculate_shipping_cost, update_offer, get_total_wallet_funds,\
htmx_invalid_offer_response, handle_perk_status, htmx_invalid_voucher_response, calculate_foreign_amount, \
get_grand_total_before_voucher, update_applied_voucher, update_total_payable, get_currency_format, broadcast_cart_change, \
get_or_lock_checkout_rate, get_cash_voucher_balance, update_costs_oobs, get_cart_totals, update_header_cart_summary,\
get_cart_summary_oob, annotate_cart_line_participation, _unlock_vouchers_for_session, _lock_vouchers_for_session,\
refresh_applied_voucher_lock, annotate_cart_line_stock, stock_error_response, render_stock_status_oob

from accounts.models import Perk, CustomerVoucher, UserPerk, UserProfile, PerkUsage
from .forms import ProformaInvoiceForm
from django.contrib import messages
from decimal import Decimal
from django.utils import timezone
from django.http import HttpResponse, HttpResponseBadRequest
from django.template.loader import render_to_string
from django.contrib.humanize.templatetags.humanize import intcomma
from django.template.defaultfilters import floatformat
from accounts.evaluators import PerkEvaluator
from django.db.models import Sum, Max
# from .tax import calculate_free_port_tax, calculate_australia_tax, calculate_new_zealand_tax,calculate_singapore_tax,calculate_malaysia_tax,calculate_korea_tax,calculate_japan_tax, calculate_taiwan_tax
from core.image_utils import safe_image_url
from django.utils import timezone as _tz


def _fmt_session_ts(value):
    """Format a session timestamp (ISO string or ms epoch int) as 'YYYY-MM-DD HH:MM'."""
    if not value:
        return ""
    try:
        if isinstance(value, str):
            dt = _tz.datetime.fromisoformat(value)
        else:
            dt = _tz.datetime.fromtimestamp(int(value) / 1000)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return ""


def _cart_id(request):
    cart_id = request.session.session_key
    if not cart_id:
        # 🌟 CRITICAL SECURITY STEP: Force Django to cycle, create, and save an active session key record right away
        request.session.create()
        cart_id = request.session.session_key
    return cart_id


def set_currency(request):
    currency_code = request.GET.get('code', 'HKD')
    response = JsonResponse({
        "status": "success",
        "redirect_url": request.META.get('HTTP_REFERER', '/'),
    })
    response.set_cookie(
        'user_currency', 
        currency_code, 
        max_age=31536000,
        samesite='Lax'
    )
    # Tell HTMX to fire refresh_forex after the cookie is set. The
    # #cart_summary_section element listens for refresh_forex and calls
    # update_exchange_rate_api, which redraws the tbody + thead.
    response['HX-Trigger'] = json.dumps({"refresh_forex": {}})
    return response


def update_exchange_rate_api(request):
    # 1. Fetch current user context parameters safely
    is_integer, current_currency_code = get_currency_format(request)

    if request.user.is_authenticated:
        cart = Cart.objects.get(user=request.user)
    else:
        cart = Cart.objects.get(cart_id=_cart_id(request), user=None)

    # 2. Leverage our utility function to calculate fresh rates AND generate the absolute timestamp
    rate = get_or_lock_checkout_rate(request, current_currency_code)
    four_digit_rate = intcomma(f"{rate:.4f}")

    # Grab the precise UNIX millisecond milestone stamped by the utility function above
    rate_expiry_timestamp = request.session.get('rate_expiry_timestamp', 0)

    # 3. Pull cart details to construct structural displays
    cart_items = cart.cartitem_set.all()
    has_physical_items = cart_items.filter(product_variation__product__is_physical=True).exists()
    has_e_items = cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
    has_cash_voucher_items = cart_items.filter(product_variation__product__is_voucher=True).exists()

    # 0. Forex Rate Layout Definition
    if current_currency_code.upper() == "CNY":
        display_rate = f"{four_digit_rate} (Base Currency｜本位貨幣)"
    else:
        display_rate = four_digit_rate

    ex_rate_html = f'<span id="locked_exchange_rate" hx-swap-oob="true" class="font-semibold">{ display_rate }</span>'
    
    # 1. Cart Subtotals
    cart_grand_total, cart_total_foreign, physical_products_total, physical_products_total_foreign, \
    e_products_total, e_products_total_foreign, voucher_products_total, voucher_products_total_foreign, \
    foreign_currency_symbol, cart_items_quantity = get_cart_totals(request, cart)

    # 2. Shipping Cost
    shipping_data = request.session.get('shipping_data', {})
    shipping_cost = Decimal(str(shipping_data.get('shipping_cost', '0.00')).replace(",", ""))
    foreign_currency_symbol, shipping_cost_foreign = calculate_foreign_amount(request, shipping_cost)
    shipping_cost_foreign_two_digit = Decimal(str(shipping_cost_foreign).replace(",", ""))
    shipping_cost_foreign = intcomma(f"{shipping_cost_foreign_two_digit:.0f}") if is_integer else intcomma(f"{shipping_cost_foreign_two_digit:.2f}")

    # # 3. Tax & Duty

    # 4. Discount / Offer
    discount_data = request.session.get('offer_applied', {})
    discount_amount = Decimal(str(discount_data.get('discount_amount', '0.00')).replace(",", ""))
    foreign_currency_symbol, offer_applied_foreign = calculate_foreign_amount(request, discount_amount)
    offer_applied_foreign_two_digit = Decimal(str(offer_applied_foreign).replace(",", ""))
    fmt_offer = intcomma(f"{offer_applied_foreign_two_digit:.0f}") if is_integer else intcomma(f"{offer_applied_foreign_two_digit:.2f}")
    display_offer = f"({fmt_offer})" if offer_applied_foreign_two_digit > 0 else fmt_offer

    # 5. Voucher
    voucher_data = request.session.get("applied_voucher", {})
    voucher_applied_amount = Decimal(str(voucher_data.get("applied_voucher_amount", '0.00')).replace(",", ""))
    foreign_currency_symbol, voucher_applied_foreign = calculate_foreign_amount(request, voucher_applied_amount)
    voucher_applied_foreign_two_digit = Decimal(str(voucher_applied_foreign).replace(",", ""))
    fmt_voucher_applied_foreign = intcomma(f"{voucher_applied_foreign_two_digit:.0f}") if is_integer else intcomma(f"{voucher_applied_foreign_two_digit:.2f}")
    display_voucher_applied_foreign = f"({fmt_voucher_applied_foreign})" if voucher_applied_foreign_two_digit > 0 else fmt_voucher_applied_foreign

    # 6. Total Payable
    total_payables_html, amount, amount_foreign = update_total_payable(request, cart)

    # 💡 BYPASS WARNINGS FOR CNY CODES
    if current_currency_code.upper() == "CNY":
        warning_html = '<div id="price-warning" hx-swap-oob="true" class="hidden"></div>'
        overlay_html = '<div id="price-overlay" hx-swap-oob="true" class="hidden"></div>'
    else:
        # Leave them alone for normal currencies to let the JS timer take control
        warning_html = ""
        overlay_html = ""

    summary_foreign_oob = [
        ex_rate_html,
        warning_html,  # 💡 Injected OOB state override
        overlay_html   # 💡 Injected OOB state override
    ]

    # -13: refresh the header ⓘ Swal, currency display, and the -10 footnote
    # timestamp on every inner currency switch. Without these, the header
    # reflects the OLD pin until the next full page load.
    header_rate_state = {
        "rate": request.session.get("locked_rate"),
        "code": request.session.get("locked_currency_code"),
        "locked_at_display": _fmt_session_ts(request.session.get("locked_at")),
        "expires_at_display": _fmt_session_ts(request.session.get("rate_expiry_timestamp")),
    }
    header_rate_html = render_to_string(
        'partials/_header_rate_info.html',
        {"rate_state": header_rate_state, "currency_selection": CURRENCIES},
        request=request,
    )
    summary_foreign_oob.append(
        f'<div id="header_rate_section" hx-swap-oob="true">{header_rate_html}</div>'
    )
    
    # -4: emit the header cart summary OOB so the dropdown's foreign total
    # updates immediately when the inner currency switch happens.
    header_cart_summary_html = update_header_cart_summary(request, cart)
    summary_foreign_oob.append(header_cart_summary_html)

    # 3f-bis-followup-6/7: emit the full cart summary <tbody> and its
    # <thead> as two OOB fragments. The thead is the column-collapse
    # owner — swapping only the tbody leaves the header columns stuck
    # on the previous layout (see F78 discussion).
    tbody_html, thead_rows_html = get_cart_summary_oob(
        request, cart, is_integer, current_currency_code, foreign_currency_symbol, rate
    )
    if tbody_html:
        summary_foreign_oob.append(tbody_html)
    if thead_rows_html:
        summary_foreign_oob.append(
            f'<table><thead id="cart_summary_thead" hx-swap-oob="true" '
            f'class="font-normal select-none border-b border-base-100">{thead_rows_html}</thead></table>'
        )

    summary_foreign_oob.append(
        f'<span id="rate_validity_note" hx-swap-oob="true">'
        f'(Valid until {header_rate_state["expires_at_display"]} UTC｜有效至 {header_rate_state["expires_at_display"]} UTC)'
        f'</span>'
    )

    broadcast_cart_change(request)
    return HttpResponse("".join(filter(None, summary_foreign_oob)))


@require_POST
def select_variation_htmx(request):
    """
    Surgically compiles and swaps left image containers and right choice panel modules
    simultaneously in a single backend response execution cycle.
    """
    product_id = request.POST.get("product_id")
    selected_var_id = request.POST.get("selected_variation")
    
    single_product = get_object_or_404(Product, id=int(product_id))
    variations = single_product.variations.filter(is_available=True)

    resolved_variation = None
    if selected_var_id and selected_var_id.isdigit():
        resolved_variation = variations.filter(id=int(selected_var_id)).first()

    exclusion_blacklist = [None, "", "NONE", "N/A", "N/A｜不適用", "N/A｜不適用"]
    has_valid_colors, has_valid_sizes, has_valid_types = False, False, False

    if resolved_variation:
        color_val = str(resolved_variation.color.color_name).strip() if resolved_variation.color else ""
        size_val = str(resolved_variation.size.size_name).strip() if resolved_variation.size else ""
        type_val = str(resolved_variation.type.type_name).strip() if resolved_variation.type else ""
        if color_val and color_val not in exclusion_blacklist: has_valid_colors = True
        if size_val and size_val not in exclusion_blacklist: has_valid_sizes = True
        if type_val and type_val not in exclusion_blacklist: has_valid_types = True
    else:
        # Fall back to checking loop properties across all available sibling options
        for var in variations:
            color_val = str(var.color.color_name).strip() if var.color else ""
            size_val = str(var.size.size_name).strip() if var.size else ""
            type_val = str(var.type.type_name).strip() if var.type else ""
            if color_val and color_val not in exclusion_blacklist: has_valid_colors = True
            if size_val and size_val not in exclusion_blacklist: has_valid_sizes = True
            if type_val and type_val not in exclusion_blacklist: has_valid_types = True

    has_any_valid_specifications = has_valid_colors or has_valid_sizes or has_valid_types
        
    gallery_list = []
    if resolved_variation:
        product_gallery = resolved_variation.productvariationgallery_set.all()
        gallery_list = [
            {"href": safe_image_url(item.image), "title": item.title}
            for item in product_gallery
        ]
        gallery_list.insert(
            0,
            {"href": safe_image_url(resolved_variation.images), "title": resolved_variation.get_sku()},
        )
        forced_image_url = safe_image_url(resolved_variation.images)
    else:
        product_gallery = single_product.productgallery_set.all()
        gallery_list = [
            {"href": safe_image_url(item.image), "title": item.title}
            for item in product_gallery
        ]
        gallery_list.insert(
            0,
            {"href": safe_image_url(single_product.images), "title": single_product.product_name},
        )
        forced_image_url = safe_image_url(single_product.images)

    is_resolved_sku = resolved_variation is not None
    displayed_price = resolved_variation.price if is_resolved_sku else (min([v.price for v in variations]) if variations.exists() else 0)
    resolved_stock = resolved_variation.stock if is_resolved_sku else 0

    session_cart_key = _cart_id(request)
    cart = Cart.objects.filter(user=request.user).first() if request.user.is_authenticated else Cart.objects.filter(cart_id=session_cart_key, user__isnull=True).first()

    # Re-evaluate live stock metrics across options
    for var in variations:
        in_cart_item = (
            CartItem.objects
            .filter(cart=cart, product_variation=var, is_active=True)
            .first()
            if cart else None
        )
        qty_in_cart = in_cart_item.quantity if in_cart_item else 0
        var.available_production_stock = var.compute_available_stock(qty_in_cart)
        var.in_cart = bool(in_cart_item)

    if is_resolved_sku and cart:
        in_cart_item = CartItem.objects.filter(cart=cart, product_variation=resolved_variation, is_active=True).first()
        if in_cart_item:
            resolved_stock = max(0, resolved_stock - in_cart_item.quantity)

    active_filters = {
        "size": resolved_variation.size.size_name if resolved_variation and resolved_variation.size else "標準",
        "color": resolved_variation.color.color_name if resolved_variation and resolved_variation.color else "標準",
        "type": resolved_variation.type.type_name if resolved_variation and resolved_variation.type else "標準"
    } if is_resolved_sku else {"size": "Tap image｜點選圖像 ↑", "color": "Tap image｜點選圖像 ↑", "type": "Tap image｜點選圖像 ↑"}

    product_content_type = ContentType.objects.get_for_model(single_product)
    reviews_list = Comment.objects.filter(content_type=product_content_type, object_id=single_product.id, is_approved=True)

    is_integer, foreign_currency_code = get_currency_format(request)
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)
    foreign_currency_symbol = foreign_symbol(foreign_currency_code)

    context = {
        "single_product": single_product,
        "variations": variations,
        "displayed_price": displayed_price,
        "selected_var_id": resolved_variation.id if resolved_variation else None,
        "is_resolved_sku": is_resolved_sku,
        "resolved_stock": resolved_stock,
        "stock_loop_range": range(1, resolved_stock + 1),
        "resolved_image_url": forced_image_url,
        "active_filters": active_filters,
        "current_main_image": forced_image_url,
        "product_gallery": gallery_list,

        "has_any_valid_specifications": has_any_valid_specifications, # 🌟 FIXED DUPLICATE: Normalized context order properties
        "has_valid_sizes": has_valid_sizes,
        "has_valid_colors": has_valid_colors,
        "has_valid_types": has_valid_types,

        "has_purchased_product_flag": check_user_has_purchased_product(request.user, single_product.id),
        "reviews_list": reviews_list,

        "foreign_currency_code": foreign_currency_code,
        "foreign_currency_symbol": foreign_currency_symbol,
        "is_integer": is_integer,
        "locked_rate": locked_rate,
        "show_foreign_price": foreign_currency_code != "CNY",
    }

    # Render out-of-band and inner template blocks cleanly
    left_gallery_html = render_to_string('store/partials/gallery_partial.html', context, request=request)
    right_panel_html = render_to_string('store/partials/product_form.html', context, request=request)

    return HttpResponse(right_panel_html + left_gallery_html)


@require_POST
def add_to_cart_htmx(request):
    """
    Surgically processes cart additions, evaluates remaining inventory stocks,
    and drops duplicate items from the member's active Wishlist tables.
    """
    product_id = request.POST.get("product_id")
    var_id = request.POST.get("selected_variation")
    quantity_added = int(request.POST.get("quantity", 1))

    single_product = get_object_or_404(Product, id=int(product_id))
    product_var = get_object_or_404(ProductVariation, id=int(var_id))
    user = request.user if request.user.is_authenticated else None

    # ── Backlog 62: purchasability + stock gate ──
    # Refuse before any CartItem write. A deactivated variation, or one
    # whose parent product is inactive / soft-deleted / unpublished, is
    # refused regardless of stock. Otherwise the ceiling is
    # compute_available_stock(existing_qty) — the cart-aware figure,
    # not raw stock. Instant e-products are excluded from the stock
    # ceiling (they are licensed once, capped to qty 1 below, not
    # refused on stock grounds).
    from .utils import stock_error_response
    if not product_var.is_purchasable:
        return stock_error_response(
            "Unavailable｜已下架",
            "This item is no longer available.<br>此商品已下架或不再販售。",
        )
    if not product_var.is_instant_eproduct:
        if user:
            _pre_cart_item = CartItem.objects.filter(
                product_variation=product_var, cart__user=user, is_active=True,
            ).first()
        else:
            _cart_id_val = _cart_id(request)
            _pre_cart_item = CartItem.objects.filter(
                product_variation=product_var,
                cart__cart_id=_cart_id_val, is_active=True,
            ).first()
        _existing_qty = _pre_cart_item.quantity if _pre_cart_item else 0
        _available_before = product_var.compute_available_stock(_existing_qty)
        if quantity_added > _available_before:
            return stock_error_response(
                "Insufficient Stock｜庫存不足",
                f"Only {_available_before} of this item remain available for your cart."
                f"<br>此商品目前僅剩 {_available_before} 件可加入您的購物車。",
            )

    # Retrieve or initialize the active basket container mapping
    if user:
        cart, _ = Cart.objects.get_or_create(user=user, defaults={'cart_id': _cart_id(request)})
        
        # 🌟 FIXED LOGIC: Automatically remove item from member's Wishlist if it's added to the cart
        UserProductList.objects.filter(
            user=user, 
            product_variation=product_var, 
            list_type='WISHLIST'
        ).delete()
    else:
        cart, _ = Cart.objects.get_or_create(cart_id=_cart_id(request), user__isnull=True)

    cart_item, created = CartItem.objects.get_or_create(
        product_variation=product_var, cart=cart, defaults={'quantity': 0, 'user': user}
    )
    if product_var.is_instant_eproduct:
        # Single-copy purchase: the download is licensed once, and
        # place_order() rejects quantity > 1 for these lines. Cap here
        # so a repeated click on Add to Cart can't push the cart over
        # the ceiling the checkout already enforces.
        cart_item.quantity = 1
    else:
        cart_item.quantity += quantity_added
    cart_item.save()

    # Re-calculate live stock matrix counts across selections
    variations = single_product.variations.filter(is_available=True)
    for var in variations:
        in_cart_item = CartItem.objects.filter(cart=cart, product_variation=var, is_active=True).first()
        var.available_production_stock = var.compute_available_stock(
            in_cart_item.quantity if in_cart_item else 0
        )
        var.in_cart = bool(in_cart_item)

    resolved_stock = product_var.compute_available_stock(cart_item.quantity)
    
    active_filters = {
        "size": product_var.size.size_name if product_var.size else "標準",
        "color": product_var.color.color_name if product_var.color else "標準",
        "type": product_var.type.type_name if product_var.type else "標準"
    }

    exclusion_blacklist = [None, "", "NONE", "N/A", "N/A｜不適用", "N/A｜不適用"]
    has_valid_colors, has_valid_sizes, has_valid_types = False, False, False

    for var in variations:
        color_val = str(var.color.color_name).strip() if var.color else ""
        size_val = str(var.size.size_name).strip() if var.size else ""
        type_val = str(var.type.type_name).strip() if var.type else ""
        if color_val and color_val not in exclusion_blacklist: has_valid_colors = True
        if size_val and size_val not in exclusion_blacklist: has_valid_sizes = True
        if type_val and type_val not in exclusion_blacklist: has_valid_types = True

    has_any_valid_specifications = has_valid_colors or has_valid_sizes or has_valid_types

    # Set gallery list view matching active selected state
    var_gallery = product_var.productvariationgallery_set.all()
    gallery_list = [
        {"href": safe_image_url(item.image), "title": item.title}
        for item in var_gallery
    ]
    gallery_list.insert(
        0,
        {"href": safe_image_url(product_var.images), "title": product_var.get_sku()},
    )

    is_integer, foreign_currency_code = get_currency_format(request)
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)
    foreign_currency_symbol = foreign_symbol(foreign_currency_code)

    context = {
        "single_product": single_product,
        "variations": variations,
        "displayed_price": product_var.price,
        "selected_var_id": product_var.id,
        "is_resolved_sku": True,
        "resolved_stock": resolved_stock,
        "stock_loop_range": range(1, resolved_stock + 1),
        "has_valid_colors": has_valid_colors,
        "has_valid_sizes": has_valid_sizes,
        "has_valid_types": has_valid_types,
        "has_any_valid_specifications": has_any_valid_specifications,
        "active_filters": active_filters,
        "current_main_image": safe_image_url(product_var.images),
        "product_gallery": gallery_list,
        "foreign_currency_code": foreign_currency_code,
        "foreign_currency_symbol": foreign_currency_symbol,
        "is_integer": is_integer,
        "locked_rate": locked_rate,
        "show_foreign_price": foreign_currency_code != "CNY",
    }

    right_panel_html = render_to_string('store/partials/product_form.html', context, request=request)
    left_gallery_html = render_to_string('store/partials/gallery_partial.html', context, request=request)
    
    cart_items = CartItem.objects.filter(cart=cart, is_active=True)
    header_context = {
        "current_cart_items": cart_items,
        "item_count": cart.get_items_count(),
        "header_cart_total": cart.get_cart_total(),
        "is_htmx_update": True
    }
    
    header_list_html = render_to_string('store/partials/header_cart_list.html', header_context, request=request)

    updated_header_summary = update_header_cart_summary(request, cart)
        
    payload_response_stream = right_panel_html + left_gallery_html + header_list_html + updated_header_summary
    # + oob_count_span + oob_total_b + oob_summary_count
    response = HttpResponse(payload_response_stream)

    # ── Backlog 57: "Added to Cart" feedback trigger ──
    # cart.get_cart_total() returns a comma-formatted string
    # (e.g. "1,280.00"). Sanitize before Decimal conversion —
    # calculate_foreign_amount does not do it internally.
    cart_grand_total_for_toast = cart.get_cart_total()
    clean_total_for_toast = re.sub(
        r'[^\d.]', '', str(cart_grand_total_for_toast)
    )
    toast_foreign_symbol, toast_foreign_amount = calculate_foreign_amount(
        request, clean_total_for_toast
    )
    response['HX-Trigger'] = json.dumps({
        "cartItemAdded": {
            "product_name": single_product.product_name,
            "sku": product_var.get_sku(),
            "quantity": quantity_added,
            "image_url": safe_image_url(product_var.images) if product_var.images else "",
            "item_count": cart.get_items_count(),
            "subtotal": str(cart_grand_total_for_toast),
            "subtotal_foreign": str(toast_foreign_amount).replace(",", ""),
            "currency_symbol": toast_foreign_symbol,
        }
    })

    return response


def get_cart_item_info(request):
    sku_id = request.GET.get("sku_id")
    user = request.user if request.user.is_authenticated else None
    try:
        if user:
            cart = Cart.objects.get(user=user)
        else:
            cart = Cart.objects.get(cart_id=_cart_id(request))
        cart_item = CartItem.objects.filter(cart=cart, is_active=True, product_variation__id=int(sku_id))
    except:
        cart = None
        cart_item = None

    return JsonResponse({"sku_id": sku_id, "cart_item": list(cart_item.values()) if cart_item else None})


def cart(request):
    print("Cart view: session applied_voucher = ", request.session.get("applied_voucher"))
    print("Cart request headers:", request.headers.get("HX-Request"), request.headers.get("HX-Target"))
    user = request.user if request.user.is_authenticated else None
    cart_id = _cart_id(request)
    wishlist = None
    addresses = None
    default_address = None
    cart = None
    cash_voucher_balance = None
    max_voucher_enterable = None

    # Foreign currency layout parameters
    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL[foreign_currency_code]
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)

    is_history_navigation = request.headers.get("HX-History-Restore-Request") == "true"

    # ─────────────────────────────────────────────────────────────
    # 🚫 CART FINALIZED BOUNCE
    # ─────────────────────────────────────────────────────────────
    # A cart can be finalized by any session that completes checkout
    # (PayPal capture, bank-transfer place_order, or zero-due
    # voucher). If this session lands on a finalized cart that it
    # did not itself finalize, treat it as stale: clear session
    # checkout state, issue a fresh cart, and bounce to the SWAL.
    #
    # The finalizing session is allowed through (finalized_by_session
    # matches) so its own order_complete page and follow-up
    # navigation are unaffected.
    if user and user.is_authenticated:
        _cart_probe = Cart.objects.filter(user=user).first()
        if (
            _cart_probe
            and _cart_probe.finalized_at is not None
            and _cart_probe.finalized_by_session != request.session.session_key
        ):
            # Clear stale checkout state before creating the fresh cart.
            for _k in (
                "applied_voucher", "offer_applied", "shipping_data",
                "cached_checkout_form_data", "active_proforma_id",
            ):
                request.session.pop(_k, None)
            request.session.modified = True

            # Rotate the cart: detach the finalized one from the user
            # (so it survives as a historical record) and create a
            # fresh empty cart. Setting user=None on the old cart
            # frees the OneToOne constraint.
            _cart_probe.user = None
            _cart_probe.save(update_fields=["user"])
            new_cart = Cart.objects.create(
                cart_id=_cart_id(request), user=user,
            )
            request.session["cart_id"] = new_cart.id
            request.session["show_stale_checkout_alert"] = {
                "title": "Cart Already Checked Out｜購物車已結帳",
                "text": (
                    "This cart was already checked out in another session. "
                    "Your previous cart items are no longer available, and "
                    "your voucher has been released. A fresh cart has been "
                    "prepared for you."
                    "<br>此購物車已在另一個視窗完成結帳。您先前的購物車商品"
                    "已不可用，現金券亦已釋出。系統已為您建立一個全新的"
                    "購物車。"
                ),
            }
            request.session.modified = True
            return redirect("cart")

    # ─────────────────────────────────────────────────────────────
    # 🧹 GLOBAL SESSION WORKSPACE CLEANUP SCRIPT
    # ─────────────────────────────────────────────────────────────
    # This runs unconditionally on every single GET landing pass of the Cart view,
    # ensuring incomplete or ghost checkout snapshots are wiped instantly.
    if 'cached_checkout_form_data' in request.session:
        del request.session['cached_checkout_form_data']
        request.session.modified = True
        print("🧹 [Session Sanitation] Stale cached_checkout_form_data successfully purged upon Cart initialization.")

    # ─────────────────────────────────────────────────────────────
    # CASE A: DELIBERATE FRESH LANDING (Forward navigation)
    # ─────────────────────────────────────────────────────────────
    if not is_history_navigation:
        # Fresh landing. We reset some caches but preserve the user's
        # applied offer and voucher — those are intents, not caches.
        #   * shipping_data — RESET. It is a computed quote, stale on any
        #     fresh landing (cart contents or rates may have changed).
        #     cart.html's "calculate shipping first" gate depends on the
        #     value being absent so the JS state machine fires correctly.
        #   * offer_applied — PRESERVE if present. A coupon the user typed
        #     and applied is a committed decision; losing it on reload was
        #     a latent bug (masked because apply_offer runs over HTMX
        #     without a navigation). Next basket mutation re-validates it.
        #   * applied_voucher — PRESERVE if present. Same reasoning; the
        #     amount is re-clamped by update_applied_voucher on any basket
        #     mutation.
        request.session["shipping_data"] = {
            "method": "DEFAULT",
            "region": "digital",
            "destination_id": "",
            "shipping_cost": "0.00",
            "shipping_cost_foreign": "0" if is_integer else "0.00"
        }
        if not request.session.get("offer_applied"):
            request.session["offer_applied"] = {
                "offer_code": "",
                "discount_amount": "0.00",
                "discount_amount_foreign": "0" if is_integer else "0.00",
            }
        if not request.session.get("applied_voucher"):
            request.session["applied_voucher"] = {
                "applied_voucher_amount": "0.00",
                "applied_voucher_amount_foreign": "0" if is_integer else "0.00",
            }
        request.session["has_physical_items"] = False
        request.session.modified = True

    # ─────────────────────────────────────────────────────────────
    # CASE B: BROWSER BACK BUTTON DETECTED (History Restore Request)
    # ─────────────────────────────────────────────────────────────
    else:
        print("♻️ Back-navigation detected. Retaining existing active shipping & voucher parameters safely.")

        # 🔒 LOCK SYSTEM SELF-HEALING AUTOMATION GATEWAY
        # The user hit 'Back' from the payment screen. We surgically release any active 
        # database-level coupon locks held by this specific browser session key.
        if user and user.is_authenticated:
            current_session_key = request.session.session_key or cart_id
            
            with transaction.atomic():
                locked_perk = UserPerk.objects.select_for_update().filter(
                    user=user,
                    is_locked=True,
                    locked_by_session=current_session_key
                ).first()
                
                if locked_perk:
                    locked_perk.is_locked = False
                    locked_perk.locked_at = None
                    locked_perk.locked_by_session = None
                    locked_perk.save(update_fields=['is_locked', 'locked_at', 'locked_by_session'])
                    print(f"🔓 [Self-Healing Engine] Successfully released coupon row lock for session: {current_session_key}")

                # 🔓 AUTOMATED VOUCHER SELF-HEALING RELEASE
                # Find any vouchers locked by this session and unlock them instantly
                locked_vouchers = CustomerVoucher.objects.select_for_update().filter(
                    owner=user,
                    is_locked=True,
                    locked_by_session=current_session_key
                )
                for voucher in locked_vouchers:
                    voucher.is_locked = False
                    voucher.locked_at = None
                    voucher.locked_by_session = None
                    voucher.locked_amount = Decimal('0.00')
                    voucher.last_touched_at = None
                    voucher.save(update_fields=[
                        'is_locked', 'locked_at', 'locked_by_session',
                        'locked_amount', 'last_touched_at',
                    ])

                # for voucher in locked_vouchers:
                #     voucher.is_locked = False
                #     voucher.locked_at = None
                #     voucher.locked_by_session = None
                #     voucher.save(update_fields=['is_locked', 'locked_at', 'locked_by_session'])
                print(f"解鎖｜Released active cash voucher holds for session: {current_session_key}")

        # 1. 🔥 THE INITIALIZATION FIX: Setup clean, blank baseline maps 
        # instead of completely deleting the dictionary reference frames!
        request.session["shipping_data"] = {
            "method": "DEFAULT",
            "region": "digital",
            "destination_id": "",
            "shipping_cost": "0.00",
            "shipping_cost_foreign": "0" if is_integer else "0.00"
        }
        request.session["offer_applied"] = {"offer_code": "", "discount_amount": "0.00", "discount_amount_foreign": "0" if is_integer else "0.00"}
        request.session["applied_voucher"] = {"applied_voucher_amount": "0.00", "applied_voucher_amount_foreign": "0" if is_integer else "0.00"}
        request.session.modified = True

    try:
        if user:
            cart, created = Cart.objects.get_or_create(user=user, defaults={'cart_id': cart_id})
            if cart: 
                refresh_applied_voucher_lock(request, cart)
            wishlist = UserProductList.objects.filter(user=user, list_type='WISHLIST').order_by('-added_date') or None 
            if wishlist:
                for wish in wishlist:
                    wish.sku = wish.product_variation.get_sku()
            
            addresses = Address.objects.filter(profile__user=user)
            default_address = addresses.filter(is_default=True).first()

            cash_voucher_balance = get_cash_voucher_balance(request)
            total_payable, total_payable_foreign = get_grand_total_before_voucher(request, cart)
            max_voucher_enterable = min(cash_voucher_balance, total_payable)
        else:
            cart, created = Cart.objects.get_or_create(cart_id=cart_id, user=None)
            cash_voucher_balance = None

        cart_items = CartItem.objects.filter(cart=cart, is_active=True).order_by(
            '-product_variation__product__is_physical', 
            'product_variation__product__is_voucher',  
            'product_variation__product__product_name' 
        )
        has_physical_items = cart_items.filter(product_variation__product__is_physical=True).exists()
        has_e_items = cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
        has_cash_voucher_items = cart_items.filter(product_variation__product__is_voucher=True).exists()
        
    except Exception as e:
        print("Cart View Generation Exception: ", e)
        cart_total = "0.00"
        cart_items_quantity = 0
        cart_items = None
        has_physical_items = False
        has_e_items = False
        has_cash_voucher_items = False

    # 2. 🔥 FORCE MASTER LEDGER ENGINE RECALCULATION
    # Runs our unified component summation before building the template data context
    _, fmt_cny_payable, fmt_fx_payable = update_total_payable(request, cart)
    
    # Reconcile offer_applied against live cart before reading into context.
    # Same reasoning as get_cart_summary_oob: the session string is a cache
    # of a prior update_offer run, not a source of truth.
    update_offer(request, cart)

    def get_session_fx(key, nested_key, fallback_val):
        val = request.session.get(key, {}).get(nested_key, None)
        return val if val is not None else fallback_val
    
    cart_total, cart_total_foreign, physical_products_total, physical_products_total_foreign, \
    e_products_total, e_products_total_foreign, voucher_products_total, voucher_products_total_foreign, \
    foreign_currency_symbol, cart_items_quantity = get_cart_totals(request, cart)

    # ── Commit 1b: cart-line participation badges ──
    # Reads the live offer from session. When no offer is applied, perk
    # is None and annotate_cart_line_participation returns {} — the badge
    # include's {% if participation %} guard then renders nothing.
    _active_offer_session = request.session.get("offer_applied", {}) or {}
    _active_offer_code = (_active_offer_session.get("offer_code") or "").strip().upper()
    _active_offer_perk = (
        Perk.objects.filter(code=_active_offer_code, is_active=True).first()
        if _active_offer_code else None
    )
    _active_offer_discount = _active_offer_session.get("discount_amount", "0.00")
    _active_offer_discount_foreign = _active_offer_session.get("discount_amount_foreign", "0.00")

    # Commit 4b-final: active voucher badge context. If a voucher is
    # applied in session, the template should render voucher_active.html
    # instead of voucher_input.html. Without this, the voucher badge
    # disappears on cart reload even though the summary still shows the
    # applied amount — the same class of bug as the offer badge.
    _active_voucher_session = request.session.get("applied_voucher", {}) or {}
    _active_voucher_amount = Decimal(
        str(_active_voucher_session.get("applied_voucher_amount", "0")).replace(",", "")
    )

    context = {
        "physical_products_total": physical_products_total,
        "e_products_total": e_products_total,
        "voucher_products_total": voucher_products_total,
        "cart_total": cart_total,
        "total_payable": fmt_cny_payable, # Sourced directly from our locked ledger engine
        "cart_items_quantity": cart_items_quantity,
        "cart": cart,
        "has_physical_items": has_physical_items, 
        "has_e_items": has_e_items,
        "has_cash_voucher_items": has_cash_voucher_items,
        "cart_items": cart_items,

        "shipping_cost": get_session_fx("shipping_data", "shipping_cost", "0.00"),
        "offer_applied": get_session_fx("offer_applied", "discount_amount", "0.00"),
        "voucher_applied": get_session_fx("applied_voucher", "applied_voucher_amount", "0.00"),
        "wishlist": wishlist,
        "cash_voucher_balance": cash_voucher_balance,
        "max_voucher_enterable": max_voucher_enterable,

        # Foreign currency configuration metrics mappings
        "physical_products_total_foreign": physical_products_total_foreign,
        "e_products_total_foreign": e_products_total_foreign,
        "voucher_products_total_foreign": voucher_products_total_foreign,
        "cart_total_foreign": fmt_fx_payable,
        "total_payable_foreign": fmt_fx_payable, 
        "currency_selection": CURRENCIES,
        "locked_rate": locked_rate,
        "foreign_currency_symbol": foreign_currency_symbol,
        "foreign_currency_code": foreign_currency_code,
        "is_integer": is_integer,
        "shipping_cost_foreign": get_session_fx("shipping_data", "shipping_cost_foreign", "0") if is_integer else get_session_fx("shipping_data", "shipping_cost_foreign", "0.00"),
        "offer_applied_foreign": get_session_fx("offer_applied", "discount_amount_foreign", "0") if is_integer else get_session_fx("offer_applied", "discount_amount_foreign", "0.00"),
        "voucher_applied_foreign": get_session_fx("applied_voucher", "applied_voucher_amount_foreign", "0") if is_integer else get_session_fx("applied_voucher", "applied_voucher_amount_foreign", "0.00"),

        "addresses": addresses,
        "default_address": default_address,
        "global_destinations": DESTINATIONS_GLOBAL,
        "greater_china_destinations": DESTINATIONS_GREATER_CHINA,
        "mainland_china_destinations": DESTINATIONS_MAINLAND_CHINA,

        "page_title": "Cart｜購物車", 
        "main_title": "Cart｜購物車",
        "sub_title_1": "Soon to be yours…Take the final step to bring them home.",
        "sub_title_2": "即刻擁有…只差一步，把心儀好物帶回家。",
        "bread_crumb_1": "首頁｜Home",
        "bread_crumb_2": "寶貝們｜Products",
        "bread_crumb_3": "購物車｜Cart",
        "bread_crumb_1_url": "/",
        "bread_crumb_2_url": "/store/products/all",
        "bread_crumb_3_url": "/carts/cart",
        # NEW (Commit 1b):
        "cart_line_participation": annotate_cart_line_participation(cart_items, _active_offer_perk),
        "cart_line_perk_code": _active_offer_code or "",
        # Backlog 62: per-line stock / purchasability annotation.
        "cart_line_stock": annotate_cart_line_stock(cart_items),
        # Commit 4b-final: active offer + voucher badge state
        "offer_code_active": _active_offer_code or "",
        "offer_discount_amount_active": _active_offer_discount,
        "offer_discount_amount_foreign_active": _active_offer_discount_foreign,
        "voucher_amount_active": (
            _active_voucher_amount if _active_voucher_amount > 0 else None
        ),
    }

    # Extract the custom notification context parameters
    stale_alert = request.session.pop("show_stale_checkout_alert", None)
    context["stale_checkout_alert"] = stale_alert
    print("LENGTH OF RENDERED HTML:", len(render(request, 'store/cart.html', context).content))
    return render(request, 'store/cart.html', context)


@require_POST
def calculate_shipping(request):
    user = request.user
    
    if user.is_authenticated:
        cart = Cart.objects.filter(user=user).first()
    else:
        cart = Cart.objects.filter(cart_id=_cart_id(request)).first()

    method = request.POST.get('shipping_accordion')
    region = request.POST.get("zone")
    destination_id = request.POST.get("destination") or request.POST.get("address_id")
    available_services = get_available_services(method, region, destination_id)
    available_services_pks = [service.pk for service in available_services]

    oob_updates = []

    # if no available_services
    if len(available_services) < 1:
        response = HttpResponse("", status=200)
        response['HX-Trigger'] = json.dumps({
            "noService": {
                "title": "Delivery Unavailable\n無法配送",
                "message": "We couldn't find a shipping method for this location.\n我們無法找到合適的配送方式。"
            }
        })
        return response
    # else:
    cart_items = CartItem.objects.filter(cart=cart, is_active=True)
    print("cart: cart_items -- ", cart_items)
    physical_items = cart_items.filter(product_variation__product__is_physical=True)   
    raw_shipping_cost = calculate_shipping_cost(request, physical_items, available_services)
    formatted_shipping_cost = intcomma(f"{raw_shipping_cost:.2f}")
    foreign_currency_symbol, formatted_shipping_cost_foreign = calculate_foreign_amount(request, raw_shipping_cost)

    request.session['shipping_data'] = {
        "method": method,
        "region": region,
        "destination_id": destination_id,
        "is_calculated": True,
        "available_services_pks": available_services_pks,
        "shipping_cost": formatted_shipping_cost,
        "foreign_currency_symbol": foreign_currency_symbol,
        "shipping_cost_foreign": formatted_shipping_cost_foreign,
    }
    request.session.modified = True

    main_badge_html = render_to_string("store/partials/shipping_result.html", {"shipping_cost": formatted_shipping_cost}, request=request)
    shipping_cost_html = f"""
        <div id="shipping-result-container" hx-swap-oob="outerHTML" class="mt-4 border-t border-dashed border-base-200">
            {main_badge_html}
        </div>
    """
        # <div id="shipping-result-container" hx-swap-oob="outerHTML" class="mt-4 border-t border-dashed border-base-300">
        #     {main_badge_html}
        # </div>
    summary_shipping_oob = f"""
        <span id="summary-shipping" hx-swap-oob="true">¥ { formatted_shipping_cost }</span>
        <span id="shipping_cost_amount_foreign" hx-swap-oob="true">{ foreign_currency_symbol } { formatted_shipping_cost_foreign }</span>
    """
    oob_updates.append(shipping_cost_html)
    oob_updates.append(summary_shipping_oob)

    active_button_html = f"""
        <div id="checkout-btn-wrapper" hx-swap-oob="true" class="mt-6">
            <a href="/carts/checkout/" id="checkout-btn" hx-boost="true" class="btn btn-success btn-sm btn-block flex items-center justify-between px-4 h-11 min-h-0 text-white rounded-xl shadow-md font-sans tracking-wide transition-all duration-200 hover:scale-[1.01] active:scale-[0.99] hover:opacity-95">
                <span class="text-left font-bold text-xs leading-tight">Proceed to Checkout<br><span class="text-[9px] font-normal opacity-80">前往結帳</span></span>
                <span><i class="fa-solid fa-arrow-right fa-sm"></i></span>
            </a>
            <!-- payment methods -->
            <div class="flex justify-around fill-primary stroke-primary my-[30px]">
                <i class="fa-brands fa-cc-paypal fa-2xl"></i>
                <i class="fa-solid fa-money-bill-transfer fa-2xl"></i>
                <i class="fa-solid fa-qrcode fa-2xl"></i>
            </div>
            <!-- Persistent Inline Disclaimer Box -->
            <div id="dap-disclaimer-box" class="mt-4 p-3 bg-warning/10 border border-warning/30 rounded-lg text-xs space-y-2 text-base-content/80">
                <p class="font-bold text-warning-content"><i class="fa-solid fa-triangle-exclamation mr-1"></i> Import Duties & Taxes (DAP Notice)</p>
                <p>Please note that orders are shipped on a <strong>DAP (Delivered at Place)</strong> basis. Prices and shipping fees shown do not include import duties, VAT, or customs clearance fees. These charges must be paid by the recipient upon arrival.</p>
                <div class="border-t border-dashed border-warning/20 my-1"></div>
                <p class="font-bold text-warning-content"><i class="fa-solid fa-triangle-exclamation mr-1"></i> 關稅與稅項確認 (DAP 條款)</p>
                <p>請注意，所有訂單均以 <strong>DAP (目的地交貨)</strong> 條件寄出。顯示的商品價格及運費不包含進口關稅、加值稅 (VAT) 或海關清關手續費。此類費用將由當地海關評定，並須由收件人在簽收時自行支付。</p>
            </div>
        </div>
    """
    oob_updates.append(active_button_html)

    # check if voucher is applied, if so, check if voucher > total payable
    if user.is_authenticated:
        updated_voucher_oob_string = update_applied_voucher(request, cart)
        oob_updates.append(updated_voucher_oob_string)

    # update total payable
    updated_summary_total_oob_string, amount, amount_foreign = update_total_payable(request, cart)
    oob_updates.append(updated_summary_total_oob_string)
   
    broadcast_cart_change(request)

    response = HttpResponse("".join(filter(None, oob_updates)))

    if region != "china":
        from core.settings_helpers import is_ddp_enabled
        if is_ddp_enabled():
            # DDP: duties are calculated at checkout and charged to
            # the customer. The tax estimates in carts/tax.py will
            # be consulted in a future session; for now, dispatch a
            # DDP notice that tells the customer duties are included.
            response['HX-Trigger'] = json.dumps({
                "showDdpDisclaimer": {
                    "title_en": "Duties & Taxes Included",
                    "title_zh": "關稅與稅項已包含",
                    "text_en": "Your order is shipped on a DDP (Delivered Duty Paid) basis. ",
                    "text_en_bold": "Import duties and taxes are calculated at checkout and included in the total. The courier will not collect any additional fees on delivery.",
                    "text_zh": "您的訂單將以 DDP (完稅後交貨) 條款寄出。",
                    "text_zh_bold": "進口關稅及稅項已於結帳時計算並包含在總額中。物流公司於派送時將不會再向您收取任何額外費用。",
                    "delivery_policy_link": "/shipping_policy/",
                    "delivery_policy_link_label": "Shipping Policy｜配送須知",
                }
            })
        else:
            # DAP: duties are the customer's responsibility at
            # destination (current live behaviour).
            response['HX-Trigger'] = json.dumps({
                "showDapDisclaimer": {
                    "title_en": "Import Duties & Taxes",
                    "title_zh": "進口關稅與稅項提示",
                    "text_en": "Your order will be shipped on a DAP (Delivered at Place) basis. ",
                    "text_en_bold": "Displayed totals exclude regional import taxes, VAT, or clearance tariffs. The courier will collect these fees directly from you prior to or upon delivery.",
                    "text_zh": "您的訂單將以 DAP (目的地交貨) 條款寄出。",
                    "text_zh_bold": "目前的結算總額不包含您所在國家/地區的進口關稅、增值稅或清關手續費。物流公司將在派送前或派送時直接向您收取此費用。",
                    "delivery_policy_link": "/shipping_policy/",
                    "delivery_policy_link_label": "Shipping Policy｜配送須知"
                }
            })

    return response


def clear_shipping_session(request):
    if 'shipping_data' in request.session:
        del request.session['shipping_data']
        
    return HttpResponse(status=204)


def reset_shipping_fragment(request):
    user = request.user

    if user.is_authenticated:
        cart = Cart.objects.filter(user=user).first()
    else:
        cart = Cart.objects.filter(cart_id=_cart_id(request)).first()

    is_history_navigation = request.headers.get("HX-History-Restore-Request") == "true"

    if not is_history_navigation and "shipping_data" in request.session:
        del request.session["shipping_data"]
    request.session.modified = True

    tba_display_html = '<div id="shipping-cost-display" class="my-4 alert alert-soft alert-success shadow-sm text-base-content/50 justify-center"> Shipping Cost｜配送費 - TBA｜待定</div>'
    foreign_currency_code = request.COOKIES.get('user_currency', 'HKD')
    foreign_currency_symbol = CURRENCY_SYMBOL[foreign_currency_code]

    shipping_oob = (
        f'<div id="shipping-result-container" hx-swap-oob="outerHTML" class="mt-4 border-t border-dashed border-base-300">{tba_display_html}</div>'
        f'<span id="summary-shipping" hx-swap-oob="true">¥ 0.00</span>'
        f'<span id="shipping_cost_amount_foreign" hx-swap-oob="true">{foreign_currency_symbol} 0.00</span>'
    )    
    total_payable_html, amount, amount_foreign = update_total_payable(request, cart)

    if is_history_navigation:
        return HttpResponse("", content_type="text/html", status=200)
    
    combined_response = (shipping_oob + total_payable_html).strip().replace("\n", "").replace("    ", "")

    return HttpResponse(combined_response)


@require_POST
def apply_offer(request):
    """
    Polymorphically processes coupon codes submitted manually by the client.
    Safely resolves both member specific vouchers and global system coupon strings.
    """
    if not request.headers.get("HX-Request"):
        return HttpResponseBadRequest("Invalid request architecture.")
        
    code_input = request.POST.get("code", "")
    if not code_input:
        return htmx_invalid_offer_response(request, "Please enter a code | 請輸入優惠碼", "")
    code = code_input.strip().upper()
    user = request.user

    perk_target = None
    user_perk = None 

    # 🔒 BUSINESS SANITATION RULE: Prevent coupon stacking mutations
    # If they are trying to apply a code, flush any existing offers first 
    request.session.pop("offer_applied", None)
    request.session.modified = True 

    # 1. Active Cart Retrieval Security Pass
    if user.is_authenticated:
        cart = Cart.objects.filter(user=user).first()
    else:
        cart = Cart.objects.filter(cart_id=_cart_id(request)).first()
        
    if not cart or cart.get_items_count() == 0:
        return htmx_invalid_offer_response(request, "Cart is Empty | 購物車是空的", "")
    
    # 2. Evaluate if code belongs to an exclusive Member UserPerk list
    if user and user.is_authenticated:
        user_perk = UserPerk.objects.filter(unique_code=code, is_used=False).first()

    if user_perk:
        # User is executing a personal unique membership code tracker
        perk_target = user_perk.perk
    else:
        # Fall back to checking global registry configurations
        perk_target = Perk.objects.filter(code=code, is_active=True).first()
        
    if not perk_target:
        return htmx_invalid_offer_response(request, "Invalid Code｜該無效優惠碼不存在。", "")

    # 3. Execute full lifecycle condition validation pass
    status = PerkEvaluator.get_eligibility_status(
        user, perk_target, session_key=request.session.session_key or "",
    )

    # Non-VALID statuses must go through handle_perk_status so each
    # status gets its specific bilingual message. The old generic
    # "Ineligible: {status}" string masked the required-auth,
    # out-of-stock, already-used, birthday-window, and new
    # RESERVED_BY_OTHER / GENDER_CHANGE_LOCKOUT distinctions.
    #
    # The min-spend gate stays in handle_perk_status's VALID case —
    # we deliberately do NOT re-check it here, because the "no items
    # participate" pre-check below should only run for a *semantically
    # valid* status; otherwise its message would mask a more
    # actionable "expired" or "already used".
    if status != "VALID":
        is_integer, _ = get_currency_format(request)
        formatted_min_spend = intcomma(f"{perk_target.safe_min_spending:.2f}")
        return handle_perk_status(
            request, status, cart, code, perk_target, formatted_min_spend,
        )

    # Pre-check: does any line participate? Only meaningful once the perk
    # itself is valid — otherwise the "no participating items" message would
    # mask a more actionable "expired" or "already used" status.
    from orders.utils import line_participates_in_platform_perk
    from carts.models import CartItem as CartItemModel

    cart_lines = list(CartItemModel.objects.filter(cart=cart, is_active=True))
    participating_lines = [
        cl for cl in cart_lines
        if line_participates_in_platform_perk(cl, perk_target)
    ]
    if not participating_lines:
        return htmx_invalid_offer_response(
            request,
            "This offer does not apply to items in your cart.｜此優惠不適用於您購物車中的商品。",
            "None of the items in your cart are eligible for this campaign.｜您購物車中沒有符合此活動條件的商品。",
        )

    formatted_min_spend = intcomma(f"{perk_target.safe_min_spending:.2f}")

    # 4. Save clean parameters into session storage state container
    request.session["offer_applied"] = {
        "offer_code": code,
        "perk_id": perk_target.id,
        "is_personal_member_code": user_perk is not None
    }
    request.session.modified = True

    # Commit 4b: create the PerkUsage reservation for global codes.
    # Personal codes (user_perk is not None) use UserPerk's own
    # is_locked / locked_at / locked_by_session — that path is
    # unchanged. Global codes have no per-user row, so we create one
    # here and let the evaluator refuse concurrent sessions via
    # RESERVED_BY_OTHER.
    #
    # Caller also passes session_key to handle_perk_status? No —
    # handle_perk_status does not re-run the evaluator. The
    # reservation check runs in the *next* apply_offer by a different
    # session (see evaluate() in File 3b), and in
    # mark_off_perk_at_checkout's second re-evaluation.
    if user and user.is_authenticated and user_perk is None:
        session_key = request.session.session_key or ""
        if session_key:
            # Release any stale reservation for THIS session first, so
            # a user re-applying after a TTL expiry does not hit the
            # partial unique constraint against their own old row.
            PerkUsage.objects.filter(
                user=user, perk=perk_target,
                consumed_at__isnull=True, cancelled_at__isnull=True,
                expires_at__lte=timezone.now(),
            ).update(cancelled_at=timezone.now())
            try:
                PerkUsage.objects.create(
                    user=user,
                    perk=perk_target,
                    session_key=session_key,
                    expires_at=timezone.now() + _td(minutes=PERK_LOCK_MINUTES),
                )
            except IntegrityError:
                # Another session holds an active reservation for
                # this (user, perk). Refuse with a distinct message
                # rather than the generic apply_offer failure.
                request.session.pop("offer_applied", None)
                request.session.modified = True
                return htmx_invalid_offer_response(
                    request,
                    "Another checkout is using this offer｜此優惠正在其他結帳視窗中使用",
                    "This offer code is already applied in another checkout window "
                    "for your account. Close that tab, or wait a few minutes for the "
                    "hold to expire.<br>"
                    "此優惠碼已在您的其他結帳視窗中使用。請關閉其他視窗，或等待幾分鐘後重試。",
                )

    # 3. Polymorphic Lookup Pipeline Track
    # First Track: Look up personal membership coupon mapping assignments safely
    # if user and user.is_authenticated:
    #     try:
    #         user_perk = UserPerk.objects.select_related('perk').get(user=user, unique_code=code)
    #         perk = user_perk.perk
    #     except UserPerk.DoesNotExist:
    #         perk = None

    # Second Track: Fall back to checking global registry matrices if member lookup missed
    # if not perk:
    #     perk = Perk.objects.filter(code=code, is_active=True).first()

    # # 4. Error Catchment Defensive Boundary
    # if not perk:
    #     return htmx_invalid_offer_response(request, "Invalid Code | 可能打錯了？", "")
    
    # 5. Check Eligibility Conditions via our custom validator helper
    # status = PerkEvaluator.get_eligibility_status(user, perk)
    # formatted_min_spend = intcomma(f"{perk.safe_min_spending:.2f}")

    # Process and return completed OOB block responses seamlessly to the DOM layers
    return handle_perk_status(request, status, cart, code, perk_target, formatted_min_spend)


def reset_offer(request):
    try:
        user = request.user
        # 1. Clear session safely
        if "offer_applied" in request.session:
            del request.session["offer_applied"]
            request.session.modified = True

        # In reset_offer, after popping offer_applied from session:
        if request.user.is_authenticated:
            PerkUsage.objects.filter(
                user=request.user,
                consumed_at__isnull=True, cancelled_at__isnull=True,
                session_key=request.session.session_key or "",
            ).update(cancelled_at=timezone.now())

        # 2. Fetch current cart
        try:
            cart = Cart.objects.get(user=user) if user.is_authenticated else Cart.objects.get(cart_id=_cart_id(request))
        except Cart.DoesNotExist:
            cart = None

        # 3. Render the blank input form layout as a clean string
        form_content = render_to_string('store/partials/offer_input.html', {}, request=request)
        
        # 4. Securely wrap it in the Out-Of-Band container target block
        offer_wrapper_oob = f'<div id="offer-form-wrapper" hx-swap-oob="true" class="w-full">{form_content}</div>'
       
        # 5. Build currency indicators
        is_integer, foreign_currency_code = get_currency_format(request)
        foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, '$')
        amount_string = "0" if is_integer else "0.00"
        
        pricing_oob = f'''
            <span id="summary-discount" hx-swap-oob="true">¥ (0.00)</span>
            <span id="discount_amount_foreign" hx-swap-oob="true">{ foreign_currency_symbol } ({amount_string})</span>
        '''

        # 6. Gather trailing layout updates (Ensuring they return strings)
        total_oob = ""
        voucher_oob = ""
        if cart:
            total_oob, amount, amount_foreign = update_total_payable(request, cart)
            voucher_oob = update_applied_voucher(request, cart)

        # 7. Combine all components into a clean, text-safe payload
        final_payload = offer_wrapper_oob + pricing_oob + total_oob + voucher_oob

        broadcast_cart_change(request)
        return HttpResponse(final_payload)
    
    except Exception as e:
        print(f"Reset Offer Error: {e}")
        # Fallback payload layout to avoid blank pages or broken containers on critical errors
        form_content = render_to_string('store/partials/offer_input.html', {}, request=request)
        fallback_oob = f'<div id="offer-form-wrapper" hx-swap-oob="true" class="w-full">{form_content}</div>'
        broadcast_cart_change(request)
        return HttpResponse(fallback_oob)
    

def apply_voucher(request):
    user = request.user
    if not user.is_authenticated:
        return htmx_invalid_voucher_response(
            request, Decimal('0.00'),
            "Login Required｜請先登入",
            "Please log in to use voucher balance.<br>請先登入後使用現金券。",
        )

    cart = Cart.objects.get(user=user)

    try:
        user_input = Decimal(str(request.POST.get('voucher_amount', '0')).replace(",", ""))
    except (ValueError, TypeError):
        return htmx_invalid_voucher_response(
            request, get_cash_voucher_balance(request),
            "Input Error\n輸入錯誤",
            "Please enter a valid number.<br>請輸入有效的數字。",
        )

    if user_input <= 0:
        return htmx_invalid_voucher_response(
            request, get_cash_voucher_balance(request),
            "Input Error\n輸入錯誤",
            "Amount must be greater than zero.<br>輸入金額必須大於0。",
        )

    session_key = request.session.session_key or ""
    if not session_key:
        return htmx_invalid_voucher_response(
            request, get_cash_voucher_balance(request),
            "Session Error｜連線錯誤",
            "Your session has not been initialised. Please refresh the page and try again.<br>您的連線尚未建立，請重新整理頁面後再試。",
        )

    total_funds = get_total_wallet_funds(request)          # wallet total, unaffected by locks
    available = get_cash_voucher_balance(request)          # total - sum(locked_amount)

    grand_total, _ = get_grand_total_before_voucher(request, cart)
    max_usable = min(total_funds, grand_total)

    # Hard ceiling: can't apply more than the wallet has, ever. This is
    # checked against total_funds (not available) because a takeover
    # could recover the locked portion if the user confirms.
    if user_input > max_usable:
        return htmx_invalid_voucher_response(
            request, available,
            "Input Error\n輸入錯誤",
            f"You can only apply up to CNY {max_usable:.2f} to this order."
            f"<br>最高抵扣金額為 CNY {max_usable:.2f}。",
        )

    # Single-session rule with abandonment recovery (2026-12-12).
    #
    # If another session holds voucher locks:
    #   - If that session has been active recently (last_touched_at
    #     within ABANDONED_LOCK_MINUTES), refuse this apply and ask
    #     the caller to wait. No confirm button, no takeover.
    #   - If that session has been silent for ABANDONED_LOCK_MINUTES,
    #     treat the lock as abandoned: release the other session's
    #     locks silently and proceed with this session's apply. The
    #     other session is not notified; if it comes back and tries
    #     to use the voucher, execute_atomic_voucher_deduction's
    #     locked_by_session filter and assert_session_voucher_drift_free
    #     will refuse at capture time.
    other_locks = CustomerVoucher.objects.filter(
        owner=user, locked_amount__gt=0,
    ).exclude(locked_by_session=session_key)

    locked_by_other = other_locks.aggregate(
        total=Sum('locked_amount'),
    )['total'] or Decimal('0.00')

    if locked_by_other > 0:
        most_recent_other_activity = other_locks.aggregate(
            latest=Max('last_touched_at'),
        )['latest']
        cutoff = timezone.now() - _td(minutes=ABANDONED_LOCK_MINUTES)
        is_abandoned = (
            most_recent_other_activity is None
            or most_recent_other_activity < cutoff
        )

        if not is_abandoned:
            # Informational SWAL only. No takeover. The badge OOB
            # carries the current `available` so the caller's UI
            # reflects the correct balance before the SWAL fires.
            badge_html = (
                f'<span id="voucher-balance" hx-swap-oob="true" '
                f'class="badge badge-neutral font-mono text-xs px-2.5 py-2.5 '
                f'rounded-lg border-none tracking-wide shrink-0">'
                f'CNY {intcomma(f"{available:.2f}")}'
                f'</span>'
            )
            response = HttpResponse(badge_html, status=200)
            response['HX-Trigger'] = json.dumps({
                "voucherLockConflict": {
                    "available": str(available),
                    "locked": str(locked_by_other),
                    "requested": str(user_input),
                    "total_funds": str(total_funds),
                    "abandon_minutes": ABANDONED_LOCK_MINUTES,
                }
            })
            return response

        # Abandoned: silently release the other session's locks and
        # fall through to the normal apply below. No SWAL, no confirm.
        other_locks.update(
            is_locked=False,
            locked_at=None,
            locked_by_session=None,
            locked_amount=Decimal('0.00'),
            last_touched_at=None,
        )

    with transaction.atomic():
        _unlock_vouchers_for_session(user, session_key)
        locked_rows, total_locked = _lock_vouchers_for_session(
            user, session_key, user_input,
        )

    if total_locked < user_input - Decimal('0.01'):
        _unlock_vouchers_for_session(user, session_key)
        return htmx_invalid_voucher_response(
            request, get_cash_voucher_balance(request),
            "Voucher Balance Engaged｜現金券已被佔用",
            "Part of your voucher balance is being claimed elsewhere. "
            "Please try again.<br>部分現金券金額正被其他視窗佔用，請重試。",
        )

    # Re-read from DB after the lock, so the badge reflects the
    # post-lock state (which already excludes this session's new lock).
    post_apply_available = get_cash_voucher_balance(request)
    formatted_voucher_applied = intcomma(f"{user_input:.2f}")
    formatted_cash_voucher_balance = intcomma(f"{post_apply_available:.2f}")

    context = {'voucher_applied': user_input}
    voucher_wrapper_oob = render_to_string('store/partials/voucher_active.html', context, request=request)

    oob_html_1 = f'<span id="voucher-balance" hx-swap-oob="true" class="badge badge-neutral font-mono text-xs px-2.5 py-2.5 rounded-lg border-none tracking-wide shrink-0">CNY {formatted_cash_voucher_balance}</span>'

    foreign_currency_symbol, formatted_voucher_applied_foreign = calculate_foreign_amount(request, user_input)
    oob_html_2 = f'''
        <span id="summary_voucher_applied" hx-swap-oob="true">¥ ({formatted_voucher_applied})</span>
        <span id="summary_voucher_applied_foreign" hx-swap-oob="true">{ foreign_currency_symbol } ({formatted_voucher_applied_foreign})</span>
    '''

    request.session["applied_voucher"] = {
        "applied_voucher_amount": str(user_input),
        "applied_voucher_amount_foreign": str(formatted_voucher_applied_foreign.replace(",", "")),
    }
    request.session.modified = True

    updated_summary_total_oob_string, _, _ = update_total_payable(request, cart)
    final_payload = voucher_wrapper_oob + oob_html_1 + oob_html_2 + updated_summary_total_oob_string
    broadcast_cart_change(request)
    return HttpResponse(final_payload)


def reset_voucher(request):
    session_key = request.session.session_key or ""

    if "applied_voucher" in request.session:
        del request.session["applied_voucher"]
        request.session.modified = True

    # Commit 4b-final: release the CustomerVoucher row locks this session
    # is holding. Without this, "Reset" would leave the DB locked for
    # VOUCHER_LOCK_MINUTES even though the user has visually cleared
    # the voucher from the cart. See apply_voucher for the lock
    # acquisition that this mirrors.
    if request.user.is_authenticated and session_key:
        _unlock_vouchers_for_session(request.user, session_key)

    try:
        cart = Cart.objects.get(user=request.user)
        cash_voucher_balance = get_cash_voucher_balance(request)
        # calculate total payable and get max_voucher_enterable
        grand_total, grand_total_foreign = get_grand_total_before_voucher(request, cart)

        limit = min(cash_voucher_balance, grand_total)

        context = {"max_voucher_enterable": limit}
        form_content = render_to_string('store/partials/voucher_input.html', context, request=request)

        voucher_wrapper_oob = f'<div id="voucher-form-wrapper" hx-swap-oob="true" class="w-full">{form_content}</div>'
        
        formatted_cash_voucher_balance = intcomma(f"{cash_voucher_balance:.2f}")
        oob_html_1 = f'<span id="voucher-balance" hx-swap-oob="true" class="badge badge-neutral font-mono text-xs px-2.5 py-2.5 rounded-lg border-none tracking-wide shrink-0">CNY {formatted_cash_voucher_balance}</span>'
        
        is_integer, foreign_currency_code = get_currency_format(request)
        foreign_currency_symbol = CURRENCY_SYMBOL[foreign_currency_code]
        amount_string = "0" if is_integer else "0.00"

        oob_html_2 = f''' 
            <span id="summary_voucher_applied" hx-swap-oob="true">¥ (0.00)</span>
            <span id="summary_voucher_applied_foreign" hx-swap-oob="true">{foreign_currency_symbol} ({amount_string})</span>
        '''

        updated_summary_total_oob_string, amount, amount_foreign = update_total_payable(request, cart)

        final_payload = voucher_wrapper_oob + oob_html_1 + oob_html_2 + updated_summary_total_oob_string

        broadcast_cart_change(request)
        return HttpResponse(final_payload)
    except Exception as e:
        print(f"Reset Voucher Error: {e}")
        # Secure error fallback wrapper return view layout block
        form_content = render_to_string('store/partials/voucher_input.html', {}, request=request)
        fallback_oob = f'<div id="voucher-form-wrapper" hx-swap-oob="true" class="w-full">{form_content}</div>'

        broadcast_cart_change(request)
        return HttpResponse(fallback_oob)   


@require_POST
def update_cart_item_qty(request, item_id):
    """
    Surgically updates a single cart item's quantity via HTMX POST.
    Enforces capacity gates to lock operational elements when warehouse stocks run thin.
    """
    htmx_htmls = []
    cart_item = get_object_or_404(CartItem, id=item_id)
    variation = cart_item.product_variation
    product_stock = variation.compute_available_stock(0) if variation else 0
    
    try:
        new_qty = int(request.POST.get('quantity', 1))
    except (ValueError, TypeError):
        new_qty = 1

    # Backlog 62: refuse if the variation is not purchasable or has no
    # available stock. Previously this clamped to 0 and saved a
    # quantity=0 row (a phantom row that renders but doesn't count).
    if variation is None or not variation.is_purchasable:
        return stock_error_response(
            "Unavailable｜已下架",
            "This item is no longer available.<br>此商品已下架或不再販售。",
        )
    if not variation.is_instant_eproduct and product_stock <= 0:
        return stock_error_response(
            "Out of Stock｜暫時缺貨",
            "This item is out of stock.<br>此商品目前缺貨。",
        )

    # Enforce strict stock boundaries before writing to database logs
    if new_qty > product_stock:
        new_qty = product_stock
    elif new_qty < 1:
        new_qty = 1

    cart_item.quantity = new_qty
    cart_item.save()

    cart = cart_item.cart
    cart_items_quantity = cart.get_items_count()
    print("cart_items_quantity: ", cart_items_quantity)
    request.session["has_physical_items"] = cart.cartitem_set.filter(
        is_active=True, 
        product_variation__product__is_physical=True
    ).exists()
    request.session.modified = True
    
    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, '$')
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)
    
    oob_updates, triggers = update_costs_oobs(request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate)
    
    # Render updated row pricing information
    subtotal = cart_item.subtotal
    formatted_subtotal = intcomma(f"{subtotal:.2f}")
    subtotal_html = f'<span id="subtotal_{item_id}" hx-swap-oob="true" class="font-mono text-xs sm:text-sm font-extrabold text-base-content leading-tight">¥&nbsp;{formatted_subtotal}</span>'
    oob_updates.append(subtotal_html)
    
    # Header: emit both CNY and foreign twins via the shared helper.
    updated_header_summary = update_header_cart_summary(request, cart)
    if updated_header_summary and str(updated_header_summary).strip():
        oob_updates.append(updated_header_summary)

    # Recompute the per-line annotation for this item only (stock may have
    # been reduced by another session's checkout between page load and now).
    _stock_info = {
        "unavailable": not variation.is_purchasable,
        "out_of_stock": (not variation.is_purchasable) or (product_stock <= 0 and new_qty <= 0),
        "available_stock": variation.compute_available_stock(new_qty),
        "at_max": (not variation.is_instant_eproduct) and (new_qty >= product_stock),
        "line_holds_last": (
            variation.is_purchasable
            and product_stock > 0
            and new_qty >= product_stock
            and new_qty > 0
        ),
        "total_stock": product_stock,
    }
    print("line_holds_last: ", (
            variation.is_purchasable
            and product_stock > 0
            and new_qty >= product_stock
            and new_qty > 0
        ))
    oob_updates.append(render_stock_status_oob(item_id, _stock_info))

    # Dim the quantity form when at max (or unavailable/out of stock).
    _form_dim = _stock_info["at_max"] or _stock_info["out_of_stock"] or _stock_info["unavailable"]
    form_html = render_to_string(
        "store/partials/cart_qty_form.html",
        {"item": cart_item, "stock_info": _stock_info, "form_dim": _form_dim},
        request=request,
    )
    oob_updates.append(
        f'<div id="quantity_form_wrapper_{item_id}" hx-swap-oob="outerHTML">'
        f'{form_html}</div>'
    )

    # ── OOB stock alert message (the plus button is re-rendered inside
    # the quantity_form_wrapper OOB above, so do not emit it separately —
    # two elements with id="plus_btn_{id}" would conflict). ──
    if _stock_info["at_max"] or _stock_info["out_of_stock"] or _stock_info["unavailable"]:
        alert_msg_oob = (
            f'<span id="stock_alert_message_{item_id}" hx-swap-oob="true" '
            f'class="text-[9px] font-bold text-error bg-error/10 px-1.5 py-0.5 '
            f'rounded ml-1 animate-pulse">Max Available｜已達庫存上限</span>'
        )
    else:
        alert_msg_oob = (
            f'<span id="stock_alert_message_{item_id}" hx-swap-oob="true" '
            f'class="inline-block transition-all duration-300"></span>'
        )
    oob_updates.append(alert_msg_oob)

    row_context = {
        "formated_subtotal": formatted_subtotal,
        "new_cart_total_count": cart_items_quantity,
        "formatted_new_cart_grand_total": cart.get_cart_total(),
    }
    change_qty_result_html = render_to_string('store/partials/change_qty_result.html', row_context, request=request)
    htmx_htmls.append(change_qty_result_html)

    final_html = "".join(filter(None, htmx_htmls))
    final_oob = "".join(filter(None, oob_updates))
    
    response = HttpResponse(final_html)
    response.content += final_oob.encode()
    
    if triggers:
        response['HX-Trigger'] = json.dumps(triggers)
        
    broadcast_cart_change(request)
    return response


@login_required(login_url="login")
@require_POST
def add_wish_to_cart(request, wish_id):
    user = request.user if request.user.is_authenticated else None
    cart, _ = Cart.objects.get_or_create(user=user, defaults={'cart_id': _cart_id(request)})
    cart_item_list_container_was_physical = cart.needs_shipping
    
    wish_item = UserProductList.objects.filter(pk=wish_id, user=user, list_type="WISHLIST").first()
    is_available = bool(
        wish_item
        and wish_item.product_variation.is_purchasable
        and wish_item.product_variation.compute_available_stock(0) > 0
    )

    cart_was_not_empty = cart.get_items_count() > 0

    variation_id = request.POST.get('variation_id')
    target_variation_pk = wish_item.product_variation.pk if wish_item else variation_id

    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, '$')
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)

    final_oob_fragments = []
    need_broadcast = False
    triggers = {}

    if wish_item and is_available:
        try:
            with transaction.atomic():
                _existing_ci = CartItem.objects.filter(
                    cart=cart, product_variation=wish_item.product_variation, is_active=True
                ).first()
                _existing_qty = _existing_ci.quantity if _existing_ci else 0
                _avail = wish_item.product_variation.compute_available_stock(_existing_qty)
                if not wish_item.product_variation.is_instant_eproduct and _avail <= 0:
                    return stock_error_response(
                        "Insufficient Stock｜庫存不足",
                        f"Only {_avail} of this item remain available for your cart."
                        f"<br>此商品目前僅剩 {_avail} 件可加入您的購物車。",
                    )
                cart_item, item_created = CartItem.objects.get_or_create(
                    cart=cart,
                    product_variation=wish_item.product_variation,
                    defaults={'quantity': 1, 'is_active': True}
                )
                if not item_created:
                    cart_item.quantity += 1
                    cart_item.save()
                wish_item.delete()
        except Exception as e:
            # Elegant fallback: Send a non-crashing alert toast to the UI on DB error
            response = HttpResponse(status=200)
            response["HX-Trigger"] = json.dumps({
                "errorMssg": {"title": "Error｜錯誤", "html": "Database action failed.<br>資料庫操作失敗。", "icon": "error"}
            })
            return response
    elif wish_item and not is_available:
        wish_item_name = f'{wish_item.product_variation.product.product_name}｜{wish_item.product_variation.get_sku}'
        return stock_error_response(
            "Out of Stock!\n暫時缺貨！",
            f"{wish_item_name} is out of stock or no longer available."
            f"<br>{wish_item_name}已缺貨或不再販售。",
        )
    elif not wish_item:
        need_broadcast = True
        
    cart_total, cart_total_foreign, physical_products_total, physical_products_total_foreign, \
    e_products_total, e_products_total_foreign, voucher_products_total, voucher_products_total_foreign, \
    foreign_currency_symbol, cart_items_quantity = get_cart_totals(request, cart)
    
    cart_items_quantity = cart.get_items_count()
    cart_total = cart.get_cart_total()

    # 0. PRIMARY TARGET INLINE SWAP
    updated_cart_items = CartItem.objects.filter(cart=cart, is_active=True).order_by(
        '-product_variation__product__is_physical', 
        'product_variation__product__is_voucher',  
        'product_variation__product__product_name' 
    )
    _active_offer_session = request.session.get("offer_applied", {}) or {}
    _active_offer_code = (_active_offer_session.get("offer_code") or "").strip().upper()
    _active_offer_perk = (
        Perk.objects.filter(code=_active_offer_code, is_active=True).first()
        if _active_offer_code else None
    )
    cart_row_context = {
        "cart_items": updated_cart_items,
        "cart_items_quantity": cart_items_quantity,
        "cart_total": cart_total,
        # NEW (Commit 1b): cart-line badges — same context the full-page
        # cart view supplies. Omitting this in any HTMX path would silently
        # drop the badge on the first cart mutation (gotcha 116).
        "cart_line_participation": annotate_cart_line_participation(updated_cart_items, _active_offer_perk),
        "cart_line_perk_code": _active_offer_code or "",
        "cart_line_stock": annotate_cart_line_stock(updated_cart_items),
    }
    main_cart_html = render_to_string("store/partials/cart_item_row.html", cart_row_context, request=request)
    final_oob_fragments.append(f'<div id="cart_item_list_container" hx-swap-oob="true" class="w-full">{main_cart_html}</div>')

    request.session["has_physical_items"] = bool(updated_cart_items.filter(product_variation__product__is_physical=True).exists())
    request.session.modified = True

    has_physical_items = updated_cart_items.filter(product_variation__product__is_physical=True).exists()
    has_e_items = updated_cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
    has_cash_voucher_items = updated_cart_items.filter(product_variation__product__is_voucher=True).exists()
    
    # 1. NAV HEADER DROPDOWN SLIDER CONTAINER (OOB)
    header_context = {
        "current_cart_items": updated_cart_items,
        "is_htmx_update": True
    }
    header_list_html = render_to_string("store/partials/header_cart_list.html", header_context, request=request)
    final_oob_fragments.append(header_list_html)
    
    # 2. UNIVERSAL NAVIGATION MINI METADATA COUNTERS (OOB)
    updated_header_summary = update_header_cart_summary(request, cart)
    if updated_header_summary and str(updated_header_summary).strip():
        final_oob_fragments.append(updated_header_summary)


    # 3. WISHLIST WRAPPER PANEL (OOB)
    updated_wishlist = UserProductList.objects.filter(user=user, list_type='WISHLIST').order_by('-added_date') if user else []
    wishlist_html = render_to_string("store/partials/wishlist_row.html", {"wishlist": updated_wishlist}, request=request)
    final_oob_fragments.append(
        f'<div id="wishlist_wrapper_ul" hx-swap-oob="true" class="wishlist_wrapper flex flex-col divide-y divide-base-200/50 w-full">{wishlist_html}</div>'
    )

    # 4. INTEGRATED COSTS CALCULATIONS RIPPLE EFFECTS
    if cart_was_not_empty:
        has_physical_items_now = updated_cart_items.filter(product_variation__product__is_physical=True).exists()
        flipped_from_digital_to_physical = has_physical_items_now and not cart_item_list_container_was_physical
        if flipped_from_digital_to_physical:
        # swap for shipping_section_wrapper
            context = {
                "is_oob": True,
                "cart": cart,
                "has_physical_items": has_physical_items
            }
            shipping_section_html = render_to_string("store/partials/shipping_section_wrapper.html", context, request=request)
            final_oob_fragments.append(shipping_section_html)

            disabled_checkout_btn_html = """
                <button id="checkout-btn" hx-swap-oob="true" class="btn btn-block btn-disabled opacity-60 flex items-center justify-between px-4 h-11 min-h-0 rounded-xl border border-base-200 font-sans tracking-wide" disabled>
                    <span class="text-left text-xs font-medium text-base-content/40 treatment-text leading-tight">Please calculate shipping first<br><span class="text-[9px] opacity-70">請先計算運費</span></span>
                    <span class="text-base-content/30"><i class="fa-solid fa-arrow-up fa-sm"></i></span>
                </button>
            """
            final_oob_fragments.append(disabled_checkout_btn_html)

        # update various costs calculation items - update costs oob
        oob_updates, costs_triggers = update_costs_oobs(
            request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate
        )
        if costs_triggers:
            triggers.update(costs_triggers)
        if oob_updates:
            final_oob_fragments.extend(oob_updates)    

    else:
        # update costs_calculations
        # addresses = Address.objects.filter(profile__user=user) if user else Address.objects.none()
        cash_voucher_balance = get_cash_voucher_balance(request) if user != None else 0
        total_payable, total_payable_foreign = get_grand_total_before_voucher(request, cart)
        max_voucher_enterable = min(cash_voucher_balance, total_payable)

        # context
        context = {
            # cart contents
            "physical_products_total": physical_products_total,
            "e_products_total": e_products_total,
            "voucher_products_total": voucher_products_total,
            "cart_total": cart_total,
            "total_payable": cart_total,
            "cart_items_quantity": cart_items_quantity,
            "cart": cart,
            "has_physical_items": has_physical_items,
            "has_e_items": has_e_items,
            "has_cash_voucher_items": has_cash_voucher_items,
            "cart_items": updated_cart_items,
            
            # other amounts
            "cash_voucher_balance": cash_voucher_balance,
            "max_voucher_enterable": max_voucher_enterable,
            "offer_applied": 0,
            "voucher_applied": 0,

            # foreign currency
            "physical_products_total_foreign": physical_products_total_foreign,
            "e_products_total_foreign": e_products_total_foreign,
            "voucher_products_total_foreign": voucher_products_total_foreign,
            "cart_total_foreign": cart_total_foreign,
            "total_payable_foreign": cart_total_foreign,
            "currency_selection": CURRENCIES,
            "locked_rate": locked_rate,
            "foreign_currency_symbol": foreign_currency_symbol,
            "foreign_currency_code": foreign_currency_code,
            "is_integer": is_integer,
            "offer_applied_foreign": 0,
            "voucher_applied_foreign": 0,

            # shipping
            "global_destinations": DESTINATIONS_GLOBAL,
            "greater_china_destinations": DESTINATIONS_GREATER_CHINA,
            "mainland_china_destinations": DESTINATIONS_MAINLAND_CHINA,
            "is_htmx_update": True
        }            
        
        full_calculations_html = render_to_string("store/partials/costs_calculations.html", context, request=request)
        final_oob_fragments.append(full_calculations_html)
        pass

    broadcast_cart_change(request)

    clean_unified_payload = "".join(filter(None, final_oob_fragments))
    response = HttpResponse(clean_unified_payload)
    
    if need_broadcast and user and target_variation_pk:
        is_already_moved = CartItem.objects.filter(cart=cart, product_variation_id=variation_id).exists()

        if is_already_moved:
            title = "Already Syncing｜已同步"
            msg =  "Item was already moved to cart.<br>該項目已移入購物車。"
            triggers["infoMssg"] = {"title": title, "html": msg, "icon": "info"}

    if triggers:
        response['HX-Trigger'] = json.dumps(triggers)

    return response


@require_POST
def delete_cart_item(request, item_id):
    """
    Surgically removes a target item row from the database via HTMX POST.
    Integrates the restructured, outsourced costs calculation engine smoothly
    to update totals, weight brackets, coupons, and vouchers in perfect sync.
    """
    user = request.user if request.user.is_authenticated else None
    cart_id = _cart_id(request)

    if user:
        cart, _ = Cart.objects.get_or_create(user=user, defaults={'cart_id': cart_id})
    else:
        cart, _ = Cart.objects.get_or_create(cart_id=cart_id, user=None)

    cart_item = CartItem.objects.filter(pk=item_id, cart=cart).first()

    variation_id = request.POST.get('variation_id')
    target_variation_pk = cart_item.product_variation.pk if cart_item else variation_id

    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, '$')
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)

    htmx_htmls = []
    triggers = {}
    need_broadcast = False

    # 1. Execute DB Atomic Removal Track
    if cart_item:
        try:
            with transaction.atomic():
                cart_item.delete()
        except Exception as e:
            response = HttpResponse(status=200)
            response["HX-Trigger"] = json.dumps({
                "errorMssg": {"title": "Error｜錯誤", "html": "Database action failed.<br>資料庫操作失敗。", "icon": "error"}
            })
            return response
    else:
        need_broadcast = True

    # 2. Extract Post-Save Active Cart QuerySets
    updated_cart_items = CartItem.objects.filter(cart=cart, is_active=True).order_by(
        '-product_variation__product__is_physical', 
        'product_variation__product__is_voucher',  
        'product_variation__product__product_name' 
    )

    cart_items_quantity = cart.get_items_count()
    cart_total = cart.get_cart_total()

    # 3. Re-render Content Card Rows List Out-of-Band
    _active_offer_session = request.session.get("offer_applied", {}) or {}
    _active_offer_code = (_active_offer_session.get("offer_code") or "").strip().upper()
    _active_offer_perk = (
        Perk.objects.filter(code=_active_offer_code, is_active=True).first()
        if _active_offer_code else None
    )
    cart_row_context = {
        "cart_items": updated_cart_items,
        "cart_items_quantity": cart_items_quantity,
        "cart_total": cart_total,
        # NEW (Commit 1b): cart-line badges — same context the full-page
        # cart view supplies. Omitting this in any HTMX path would silently
        # drop the badge on the first cart mutation (gotcha 116).
        "cart_line_participation": annotate_cart_line_participation(updated_cart_items, _active_offer_perk),
        "cart_line_perk_code": _active_offer_code or "",
        "cart_line_stock": annotate_cart_line_stock(updated_cart_items),
    }

    main_cart_html = render_to_string("store/partials/cart_item_row.html", cart_row_context, request=request)
    htmx_htmls.append(f'<div id="cart_item_list_container" hx-swap-oob="true" class="w-full">{main_cart_html}</div>')

    # Update background session flags
    has_physical = bool(updated_cart_items.filter(product_variation__product__is_physical=True).exists())
    request.session["has_physical_items"] = has_physical
    request.session.modified = True    

    # NAV HEADER DROPDOWN SLIDER CONTAINER (OOB)
    header_context = {
        "current_cart_items": updated_cart_items,
        "is_htmx_update": True
    }
    header_list_html = render_to_string("store/partials/header_cart_list.html", header_context, request=request)
    htmx_htmls.append(header_list_html)

    # COSTS_CALCULATIONS
    if cart_items_quantity > 0:
        # 💡 Sourced sequentially to pull perfectly balanced coupon, voucher, and shipping rules!
        oob_updates, costs_triggers = update_costs_oobs(
            request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate
        )
        if costs_triggers:
            triggers.update(costs_triggers)
        if oob_updates:
            htmx_htmls.extend(oob_updates)
            
    else:
        updated_header_summary = update_header_cart_summary(request, cart)
        if updated_header_summary and str(updated_header_summary).strip():
            htmx_htmls.append(updated_header_summary)

        # 📉 5. EMPTY CART FALLBACK: Reset everything back to pristine baseline layout parameters
        cart_grand_total, cart_total_foreign, physical_products_total, physical_products_total_foreign, \
        e_products_total, e_products_total_foreign, voucher_products_total, voucher_products_total_foreign, \
        foreign_currency_symbol, cart_items_quantity = get_cart_totals(request, cart)

        addresses = Address.objects.filter(profile__user=user) if user else Address.objects.none()
        has_e_items = updated_cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
        has_cash_voucher_items = updated_cart_items.filter(product_variation__product__is_voucher=True).exists()
        cash_voucher_balance = get_cash_voucher_balance(request) if user is not None else 0

        total_payable, total_payable_foreign = get_grand_total_before_voucher(request, cart)
        max_voucher_enterable = min(cash_voucher_balance, total_payable)
        
        context = {
            "physical_products_total": physical_products_total,
            "e_products_total": e_products_total,
            "voucher_products_total": voucher_products_total,
            "cart_total": cart_total,
            "total_payable": cart_total,
            "cart_items_quantity": cart_items_quantity,
            "cart": cart,
            "has_physical_items": False,
            "has_e_items": has_e_items,
            "has_cash_voucher_items": has_cash_voucher_items,
            "cart_items": updated_cart_items,
            
            "cash_voucher_balance": cash_voucher_balance,
            "max_voucher_enterable": max_voucher_enterable,

            "physical_products_total_foreign": physical_products_total_foreign,
            "e_products_total_foreign": e_products_total_foreign,
            "voucher_products_total_foreign": voucher_products_total_foreign,
            "cart_total_foreign": cart_total_foreign,
            "total_payable_foreign": cart_total_foreign,
            "currency_selection": CURRENCIES,
            "locked_rate": locked_rate,
            "foreign_currency_symbol": foreign_currency_symbol,
            "foreign_currency_code": foreign_currency_code,
            "is_integer": is_integer,
            "offer_applied_foreign": "0" if is_integer else "0.00",
            "voucher_applied_foreign": "0" if is_integer else "0.00",

            "addresses": addresses,
            "default_address": addresses.filter(is_default=True).first(),
            "global_destinations": DESTINATIONS_GLOBAL,
            "greater_china_destinations": DESTINATIONS_GREATER_CHINA,
            "mainland_china_destinations": DESTINATIONS_MAINLAND_CHINA,
            "is_htmx_update": True
        }            
        
        empty_calculations_html = render_to_string("store/partials/costs_calculations.html", context, request=request)
        htmx_htmls.append(empty_calculations_html)

    # 6. Dispatch Payload Package
    broadcast_cart_change(request)

    clean_unified_htmx_htmls = "".join(filter(None, htmx_htmls))
    response = HttpResponse(clean_unified_htmx_htmls)

    if need_broadcast and target_variation_pk:
        is_still_in_basket = CartItem.objects.filter(cart=cart, product_variation_id=target_variation_pk).exists()
        if not is_still_in_basket:
            title, msg = ("Already Deleted | 已刪除", "This item was already removed from your cart in another window.<br>該項目已在其他視窗中從購物車中刪除。") 
            triggers["infoMssg"] = {"title": title, "html": msg, "icon": "info"}

    if triggers:
        response["HX-Trigger"] = json.dumps(triggers)

    return response


@require_POST
@login_required(login_url="login")
def add_to_wishlist(request, item_id):
    user = request.user if request.user.is_authenticated else None
    cart, _ = Cart.objects.get_or_create(user=user, defaults={'cart_id': _cart_id(request)})
    cart_item = CartItem.objects.filter(pk=item_id, cart=cart).first()
    
    variation_id = request.POST.get('variation_id')
    target_variation_pk = cart_item.product_variation.pk if cart_item else variation_id

    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, '$')
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)

    final_oob_fragments = []
    triggers = {}
    need_broadcast = False
    
    if cart_item and user:
        try:
            with transaction.atomic():
                UserProductList.objects.get_or_create(
                    user=user,
                    product_variation=cart_item.product_variation,
                    list_type='WISHLIST'
                )
                cart_item.delete()
        except Exception as e:
            response = HttpResponse(status=200)
            response["HX-Trigger"] = json.dumps({
                "errorMssg": {"title": "Error｜錯誤", "html": "Database action failed.<br>資料庫操作失敗。", "icon": "error"}
            })
            return response
    else:
        need_broadcast = True
    
    updated_cart_items = CartItem.objects.filter(cart=cart, is_active=True).order_by(
        '-product_variation__product__is_physical', 
        'product_variation__product__is_voucher',  
        'product_variation__product__product_name' 
    )

    cart_items_quantity = cart.get_items_count()
    cart_total = cart.get_cart_total()

    # 0. PRIMARY TARGET INLINE SWAP
    # updated_cart_items = CartItem.objects.filter(cart=cart, is_active=True)
    _active_offer_session = request.session.get("offer_applied", {}) or {}
    _active_offer_code = (_active_offer_session.get("offer_code") or "").strip().upper()
    _active_offer_perk = (
        Perk.objects.filter(code=_active_offer_code, is_active=True).first()
        if _active_offer_code else None
    )
    cart_row_context = {
        "cart_items": updated_cart_items,
        "cart_items_quantity": cart_items_quantity,
        "cart_total": cart_total,
        # NEW (Commit 1b): cart-line badges — same context the full-page
        # cart view supplies. Omitting this in any HTMX path would silently
        # drop the badge on the first cart mutation (gotcha 116).
        "cart_line_participation": annotate_cart_line_participation(updated_cart_items, _active_offer_perk),
        "cart_line_perk_code": _active_offer_code or "",
        "cart_line_stock": annotate_cart_line_stock(updated_cart_items),
    }
    main_cart_html = render_to_string("store/partials/cart_item_row.html", cart_row_context, request=request)
    final_oob_fragments.append(f'<div id="cart_item_list_container" hx-swap-oob="true" class="w-full">{main_cart_html}</div>')

    request.session["has_physical_items"] = bool(updated_cart_items.filter(product_variation__product__is_physical=True).exists())
    request.session.modified = True

    # 1. NAV HEADER DROPDOWN SLIDER CONTAINER (OOB)
    header_context = {
        "current_cart_items": updated_cart_items,
        "is_htmx_update": True
    }
    header_list_html = render_to_string("store/partials/header_cart_list.html", header_context, request=request)
    final_oob_fragments.append(header_list_html)

    # COSTS_CALCULATIONS
    if cart_items_quantity > 0:
        # 💡 Sourced sequentially to pull perfectly balanced coupon, voucher, and shipping rules!
        oob_updates, costs_triggers = update_costs_oobs(
            request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate
        )
        if costs_triggers:
            triggers.update(costs_triggers)
        if oob_updates:
            final_oob_fragments.extend(oob_updates)

    else:
        updated_header_summary = update_header_cart_summary(request, cart)
        if updated_header_summary and str(updated_header_summary).strip():
            final_oob_fragments.append(updated_header_summary)

        cart_grand_total, cart_total_foreign, physical_products_total, physical_products_total_foreign, \
        e_products_total, e_products_total_foreign, voucher_products_total, voucher_products_total_foreign, \
        foreign_currency_symbol, cart_items_quantity = get_cart_totals(request, cart)

        addresses = Address.objects.filter(profile__user=user) if user else Address.objects.none()
        has_e_items = updated_cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
        has_cash_voucher_items = updated_cart_items.filter(product_variation__product__is_voucher=True).exists()
        cash_voucher_balance = get_cash_voucher_balance(request) if user is not None else 0

        total_payable, total_payable_foreign = get_grand_total_before_voucher(request, cart)
        max_voucher_enterable = min(cash_voucher_balance, total_payable)
        
        context = {
            "physical_products_total": physical_products_total,
            "e_products_total": e_products_total,
            "voucher_products_total": voucher_products_total,
            "cart_total": cart_total,
            "total_payable": cart_total,
            "cart_items_quantity": cart_items_quantity,
            "cart": cart,
            "has_physical_items": False,
            "has_e_items": has_e_items,
            "has_cash_voucher_items": has_cash_voucher_items,
            "cart_items": updated_cart_items,
            
            "cash_voucher_balance": cash_voucher_balance,
            "max_voucher_enterable": max_voucher_enterable,

            "physical_products_total_foreign": physical_products_total_foreign,
            "e_products_total_foreign": e_products_total_foreign,
            "voucher_products_total_foreign": voucher_products_total_foreign,
            "cart_total_foreign": cart_total_foreign,
            "total_payable_foreign": cart_total_foreign,
            "currency_selection": CURRENCIES,
            "locked_rate": locked_rate,
            "foreign_currency_symbol": foreign_currency_symbol,
            "foreign_currency_code": foreign_currency_code,
            "is_integer": is_integer,
            "offer_applied_foreign": "0" if is_integer else "0.00",
            "voucher_applied_foreign": "0" if is_integer else "0.00",

            "addresses": addresses,
            "default_address": addresses.filter(is_default=True).first(),
            "global_destinations": DESTINATIONS_GLOBAL,
            "greater_china_destinations": DESTINATIONS_GREATER_CHINA,
            "mainland_china_destinations": DESTINATIONS_MAINLAND_CHINA,
            "is_htmx_update": True
        }            
        
        empty_calculations_html = render_to_string("store/partials/costs_calculations.html", context, request=request)
        final_oob_fragments.append(empty_calculations_html)

    # 3. WISHLIST WRAPPER PANEL (OOB)
    updated_wishlist = UserProductList.objects.filter(user=user, list_type='WISHLIST').order_by('-added_date') if user else []
    wishlist_html = render_to_string("store/partials/wishlist_row.html", {"wishlist": updated_wishlist}, request=request)
    final_oob_fragments.append(
        f'<div id="wishlist_wrapper_ul" hx-swap-oob="true" class="wishlist_wrapper flex flex-col divide-y divide-base-200/50 w-full">{wishlist_html}</div>'
    )

    broadcast_cart_change(request)

    clean_unified_payload = "".join(filter(None, final_oob_fragments))
    response = HttpResponse(clean_unified_payload)

    if need_broadcast and user and target_variation_pk:
        is_already_moved = UserProductList.objects.filter(
            user=user, 
            product_variation_id=target_variation_pk, 
            list_type='WISHLIST'
        ).exists()
        
        if is_already_moved:
            title = "Already Synchronized | 已同步"
            msg = "This item was already moved to your wishlist in another window.<br>該項目已在其他視窗中移入未來購物清單。"
            triggers["infoMssg"] = {"title": title, "html": msg, "icon": "info"}

    if triggers:
        response["HX-Trigger"] = json.dumps(triggers)

    return response


@login_required(login_url="login")
@require_POST
def delete_wishlist_item(request, wish_id):
    user = request.user if request.user.is_authenticated else None
    cart, _ = Cart.objects.get_or_create(user=user, defaults={'cart_id': _cart_id(request)})
    wish_item = UserProductList.objects.filter(pk=wish_id, user=request.user, list_type="WISHLIST").first()
    source = request.POST.get("source")

    variation_id = request.POST.get('variation_id')
    target_variation_pk = wish_item.product_variation.pk if wish_item else variation_id

    response_html = ""
    need_broadcast = False
    triggers = {}

    if wish_item:
        try:
            with transaction.atomic():        
                wish_item.delete()
        except Exception as e:
            # Elegant fallback: Send a non-crashing alert toast to the UI on DB error
            response = HttpResponse(status=200)
            response["HX-Trigger"] = json.dumps({
                "errorMssg": {"title": "Error｜錯誤", "html": "Database action failed.<br>資料庫操作失敗。", "icon": "error"}
            })
            return response
    else:
        need_broadcast = True

    updated_wishlist = UserProductList.objects.filter(user=user, list_type="WISHLIST")
    context = {
        "wishlist": updated_wishlist,
        "is_htmx_update": True  # To trigger hx-swap-oob="true" in the partial
    }

    if source == "dashboard":
        response_html = render_to_string('accounts/partials/wishlist_item.html', context, request=request)

    elif source == "cart":
        response_html = render_to_string('store/partials/wishlist_row.html', context, request=request)

        # 🔒 THE EMPTY STATE SHIELD: If the last item was just deleted, 
        # intercept and wrap the template with a targeted out-of-band swap selector.
        if not updated_wishlist.exists():
            print(f"🧹 Wishlist is now empty for user {user}. Injecting OOB empty canvas reset.")
            response_html = f"""
                <div id="wishlist_wrapper_ul" hx-swap-oob="true" class="wishlist_wrapper flex flex-col divide-y divide-base-200/50 w-full">
                    {response_html}
                </div>
            """.strip()


    broadcast_cart_change(request)
    response = HttpResponse(response_html)


    if need_broadcast and user and target_variation_pk:
        is_still_in_wishlist = UserProductList.objects.filter(user=user, list_type="WISHLIST", product_variation_id=target_variation_pk).exists()
        
        if not is_still_in_wishlist:
            title, msg = ("Item Removed | 項目已移除", "This item was removed from your wishlist in another tab.<br>此項目已在另一分頁中從清單移除。"),
            triggers["infoMssg"] = {"title": title, "html": msg, "icon": "info"}

    if triggers:
        response["HX-Trigger"] = json.dumps(triggers)

    return response


@require_POST
@login_required(login_url="login")
def add_to_favorite(request, variation_id):
    user = request.user
    product_variation = ProductVariation.objects.filter(pk=variation_id, is_available=True).first()
    if product_variation:
        try:
            favorite_item = UserProductList.objects.get(user=user, product_variation=product_variation, list_type="FAVORITE")
            favorite_item_name = favorite_item.product_variation.product.product_name
            response = HttpResponse(status=204)
            response['HX-Trigger'] = json.dumps({
                "infoMssg": {
                    "title": "Already done!\n已在您的收藏清單中！",
                    "html": f"{favorite_item_name} is already in your favorites.!<br><br>{favorite_item_name}已在您的收藏清單中！",
                    "icon": "info"
                }
            })
            return response
        except UserProductList.DoesNotExist:
            favorite_item = UserProductList.objects.create(
                user=user,
                product_variation=product_variation,
                list_type="FAVORITE"
            )
            favorite_item_name = favorite_item.product_variation.product.product_name
            response = HttpResponse(status=204)
            response['HX-Trigger'] = json.dumps({
                "successMssg": {
                    "title": "Added!｜已收藏！",
                    "html": f"{favorite_item_name} has been added to your favorites.!<br><br>{favorite_item_name}已被收藏在您的收藏清單中！",
                    "icon": "success"
                }
            })
            return response


@never_cache
def checkout(request):
    print("Checkout view: session applied_voucher = ", request.session.get("applied_voucher"))
    user = request.user

    # Fetch the cart based on authentication status
    if user.is_authenticated:
        cart = Cart.objects.filter(user=user).first()
    else:
        cart = Cart.objects.filter(cart_id=_cart_id(request)).first()

    # Finalized-cart bounce (Scope 2). Same reasoning as cart()'s
    # bounce: a session other than the finalizer must not proceed
    # through checkout on a finalized cart. Bail before any writes.
    if (
        cart
        and cart.finalized_at is not None
        and cart.finalized_by_session != request.session.session_key
    ):
        if request.headers.get("HX-Request"):
            response = HttpResponse("", status=200)
            response["HX-Redirect"] = "/carts/cart/"
            return response
        return redirect("cart")

    # -----------------------------------------------------------------
    # 🌟 CRITICAL GATEKEEPER: Stop Stale Checkouts on Forward Navigation
    # -----------------------------------------------------------------
    if cart:
        cart_items = cart.cartitem_set.filter(is_active=True)
    else:
        cart_items = CartItem.objects.none()

    has_physical_items = cart_items.filter(product_variation__product__is_physical=True).exists()
    has_e_items = cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
    has_voucher_items = cart_items.filter(product_variation__product__is_voucher=True).exists()

    # -----------------------------------------------------------------
    # 🔒 LOGOUT INTERCEPT LAYER: Bounce logged-out users back to the cart
    # -----------------------------------------------------------------
    # If the user logged out, their cart_items count drops to 0 or their session changes.
    # Bypassing the white screen / crash track completely.
    if not cart or cart_items.count() == 0:
        if request.headers.get("HX-Request"):
            response = HttpResponse("", status=200)
            response["HX-Redirect"] = "/carts/cart/"
            return response
        messages.warning(request, "Your session has changed or your cart is empty.｜您的工作階段已變更或購物車已空，請重新檢視。")
        return redirect('cart')

    # ── Backlog 62: pre-flight stock / purchasability check ──
    # Any line whose variation is no longer purchasable (deactivated,
    # product soft-deleted/unpublished) or whose cart quantity exceeds
    # the cart-aware available stock blocks checkout and bounces to the
    # cart, where the row is annotated out_of_stock.
    _stock_problem = None
    for _line in cart_items.select_related('product_variation'):
        _v = _line.product_variation
        if _v is None or not _v.is_purchasable:
            _stock_problem = (
                "An item in your cart is no longer available. "
                "Please review your cart.｜購物車中有商品已下架或不再販售，請重新檢視購物車。"
            )
            break
        if not _v.is_instant_eproduct and _v.compute_available_stock(0) < _line.quantity:
            _stock_problem = (
                f"Insufficient stock for {_v.get_sku()}. "
                "Please adjust the quantity.｜"
                f"{_v.get_sku()} 庫存不足，請調整數量。"
            )
            break
    if _stock_problem:
        if request.headers.get("HX-Request"):
            response = HttpResponse("", status=200)
            response["HX-Redirect"] = "/carts/cart/"
            response["HX-Trigger"] = json.dumps({
                "errorMssg": {
                    "title": "Stock Changed｜庫存已變動",
                    "text": _stock_problem,
                    "icon": "error",
                }
            })
            return response
        messages.warning(request, _stock_problem)
        return redirect("cart")

    # ── NEW: Validate applied voucher against DB ──
    # If another session executed a takeover between A's cart landing
    # and A's checkout arrival, A's session may still show "¥50 applied"
    # even though the lock now belongs to B. refresh_applied_voucher_lock
    # re-acquires (or wipes) to bring the session into agreement with the
    # DB. Without this, A lands on checkout with a stale "¥50 applied",
    # and only discovers the loss at payment time via VoucherBalanceError.
    if user.is_authenticated and cart:
        _voucher_before = Decimal(
            str(request.session.get("applied_voucher", {})
                .get("applied_voucher_amount", "0")).replace(",", "")
        )
        refresh_applied_voucher_lock(request, cart)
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
                # The messages framework won't persist across an HX-Redirect
                # cleanly unless the session is saved. Store it for the cart view.
                messages.warning(request, msg)
                return response
            messages.warning(request, msg)
            return redirect("cart")

    # -------------------------------------------------------------
    # 1. SHARED PRE-FLIGHT BOUNDARY CONTEXT (Executes for both GET & POST)
    # -------------------------------------------------------------
    shipping_data = request.session.get("shipping_data", {})
    offer_data = request.session.get("offer_applied", {})
    voucher_data = request.session.get("applied_voucher", {})

    # ── Commit 4b-final: offer-drift check on GET ──
    # If the cart has changed since apply_offer computed the discount,
    # the session value and the current cart base diverge. Refuse entry
    # to checkout and ask the user to reapply. This closes the Scenario 8
    # manipulation surface (user applies offer, deletes items, then
    # checks out with the stale higher discount).
    #
    # The check runs on GET and POST. On GET, it is a refusal + redirect.
    # On POST, it also protects against a direct form submission with a
    # tampered cart.
    if offer_data.get("offer_code"):
        from accounts.models import Perk
        from orders.utils import compute_perk_discount_base
        _drift_perk = Perk.objects.filter(
            code=offer_data["offer_code"].strip().upper(), is_active=True,
        ).first()
        if _drift_perk:
            _current_base = compute_perk_discount_base(cart, _drift_perk)
            if _drift_perk.discount_type == 'percentage':
                _current_expected = (
                    _current_base * _drift_perk.discount_value / Decimal('100')
                ).quantize(Decimal('0.01'))
            elif _drift_perk.discount_type == 'fixed_amount':
                _current_expected = min(_drift_perk.discount_value, _current_base).quantize(Decimal('0.01'))
            else:
                _current_expected = Decimal('0.00')
            _session_value = Decimal(
                str(offer_data.get("discount_amount", "0")).replace(",", "")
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

    is_integer, current_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL[current_currency_code]

    if not shipping_data or shipping_data == {}:
        if has_physical_items:
            messages.warning(request, "Please calculate shipping first.｜請先計算運費以繼續結帳。")
            return redirect('cart')
        else:
            shipping_data = {
                "method": "DEFAULT",
                "region": "digital",
                "destination_id": "",
                "shipping_cost": "0.00",
                "shipping_cost_foreign": "0" if is_integer else "0.00"
            }
            request.session["shipping_data"] = shipping_data
            request.session.modified = True

    raw_method = shipping_data.get("method", "dropdown")
    method_to_source_map = {
        "saved_address": "ADDRESS_BOOK",
        "ADDRESS_BOOK": "ADDRESS_BOOK",
        "dropdown": "DEFAULT",
        "DEFAULT": "DEFAULT"
    }
    db_destination_source = method_to_source_map.get(raw_method, "DEFAULT")

    _, total_due_str, total_due_foreign_str = update_total_payable(request, cart)
    locked_rate = get_or_lock_checkout_rate(request, current_currency_code)

    def clean_for_db(val):
        if val is None:
            return 0.00
        if isinstance(val, str):
            sanitized = re.sub(r'[^\d.-]', '', val).strip()
            return float(sanitized) if sanitized else 0.00
        return float(val)

    fx_shipping_clean = clean_for_db(shipping_data.get("shipping_cost_foreign"))
    fx_offer_clean = clean_for_db(offer_data.get("discount_amount_foreign"))
    fx_voucher_clean = clean_for_db(voucher_data.get("applied_voucher_amount_foreign"))
    fx_payable_clean = clean_for_db(total_due_foreign_str)

    fx_physical_clean = (
        fx_payable_clean 
        + fx_offer_clean 
        + fx_voucher_clean 
        - fx_shipping_clean 
        - clean_for_db(cart.get_e_products_subtotal_foreign(current_currency_code, locked_rate)) 
        - clean_for_db(cart.get_voucher_products_subtotal_foreign(current_currency_code, locked_rate))
    )

    if has_physical_items and has_voucher_items:
        display_mode = "PHYSICAL_AND_VOUCHER"
    elif has_physical_items:
        display_mode = "PHYSICAL"
    elif has_voucher_items:
        display_mode = "VOUCHER_ONLY"
    else:
        display_mode = "EPRODUCT_ONLY"

    checkout_info, _ = CheckoutInfo.objects.update_or_create(
        cart=cart,
        defaults={
            "user": user if user.is_authenticated else None,
            "display_mode": display_mode,
            "cart_total": clean_for_db(cart.get_cart_total()),
            "cart_total_foreign": float(fx_physical_clean) + clean_for_db(cart.get_e_products_subtotal_foreign(current_currency_code, locked_rate)) + clean_for_db(cart.get_voucher_products_subtotal_foreign(current_currency_code, locked_rate)),
            "destination_source": db_destination_source,
            "default_zone": shipping_data.get("region") if db_destination_source == "DEFAULT" else "",
            "default_destination": shipping_data.get("destination_id") if db_destination_source == "DEFAULT" else "",
            "address_id": shipping_data.get("destination_id") if db_destination_source == "ADDRESS_BOOK" else "",
            "shipping_cost": clean_for_db(shipping_data.get("shipping_cost")),
            "shipping_cost_amount_foreign": fx_shipping_clean,
            "offer_code": offer_data.get("offer_code", ""),
            "discount_amount": clean_for_db(offer_data.get("discount_amount")),
            "discount_amount_foreign": fx_offer_clean,
            "voucher_applied": clean_for_db(voucher_data.get("applied_voucher_amount")),
            "applied_voucher_amount_foreign": fx_voucher_clean,
            "tax_amount": 0.00,
            "tax_amount_foreign": 0.00,
            "total_due": clean_for_db(total_due_str),
            "total_due_foreign": fx_payable_clean,
            "locked_exchange_rate": clean_for_db(locked_rate),
            "currency_code": request.session.get('foreign_currency_code', 'HKD'),
        }
    )

    address = None
    state = None
    country = ""

    if display_mode in ["EPRODUCT_ONLY", "VOUCHER_ONLY"]:
        state = "Digital"
        country = "XX"  
    else:
        session_method = shipping_data.get("method", "").strip()
        session_dest_id = shipping_data.get("destination_id", "").strip()
        session_region = shipping_data.get("region", "").strip()

        if session_method in ["saved_address", "ADDRESS_BOOK", "address_id"] and session_dest_id:
            address = Address.objects.filter(id=int(session_dest_id)).first() if session_dest_id.isdigit() else Address.objects.filter(id=session_dest_id).first()
            if address:
                state = address.state_province_region
                country = address.country
        elif session_method == "dropdown" or session_region:
            if session_region == "china":
                state = session_dest_id  
                country = "CN"
            else:
                state = None
                country = session_dest_id 

        if not country and user.is_authenticated:
            fallback_address = Address.objects.filter(profile__user=user, is_default=True).first()
            if fallback_address:
                address = fallback_address
                state = fallback_address.state_province_region
                country = fallback_address.country

    # -------------------------------------------------------------
    # 2. POST ORDER SUBMISSION PIPELINE
    # -------------------------------------------------------------
    if request.method == "POST":
        print("POST REQUEST")
        post_data = request.POST.copy()
        
        if display_mode in ["EPRODUCT_ONLY", "VOUCHER_ONLY"]:
            post_data['country'] = "XX"
            post_data['state_province_region'] = "Digital"

        proforma_invoice_form = ProformaInvoiceForm(post_data, display_mode=display_mode)

        if display_mode not in ["EPRODUCT_ONLY", "VOUCHER_ONLY"] and country:
            proforma_invoice_form.data = proforma_invoice_form.data.copy()
            proforma_invoice_form.data['country'] = country
            if country == "CN" and state:
                proforma_invoice_form.data['state_province_region'] = state

        if proforma_invoice_form.is_valid():
            form_payload_cache = {
                'email': proforma_invoice_form.cleaned_data.get('email', ''),
                'recipient_first_name': proforma_invoice_form.cleaned_data.get('recipient_first_name', ''),
                'recipient_last_name': proforma_invoice_form.cleaned_data.get('recipient_last_name', ''),
                'recipient_mobile_area': proforma_invoice_form.cleaned_data.get('recipient_mobile_area', ''),
                'recipient_mobile_number': proforma_invoice_form.cleaned_data.get('recipient_mobile_number', ''),
                'address_line_1': proforma_invoice_form.cleaned_data.get('address_line_1', ''),
                'address_line_2': proforma_invoice_form.cleaned_data.get('address_line_2', ''),
                'city': proforma_invoice_form.cleaned_data.get('city', ''),
                'state_province_region': proforma_invoice_form.cleaned_data.get('state_province_region', ''),
                'country': proforma_invoice_form.cleaned_data.get('country', ''),
                'postal_code': proforma_invoice_form.cleaned_data.get('postal_code', ''),
                'recipient_email': proforma_invoice_form.cleaned_data.get('recipient_email', ''),
                'gift_message': proforma_invoice_form.cleaned_data.get('gift_message', ''),
                'delivery_note': proforma_invoice_form.cleaned_data.get('delivery_note', ''),
                'do_not_send_invoice': proforma_invoice_form.cleaned_data.get('do_not_send_invoice', False),
            }
            current_session_key = request.session.session_key or _cart_id(request)
            applied_voucher_str = voucher_data.get("applied_voucher_amount", "0.00")
            target_voucher_lock = Decimal(str(applied_voucher_str).replace(",", ""))

            if user.is_authenticated and target_voucher_lock > 0:
                current_session_lock_total = CustomerVoucher.objects.filter(
                    owner=user, locked_by_session=current_session_key, locked_amount__gt=0,
                ).aggregate(total=Sum('locked_amount'))['total'] or Decimal('0.00')

                if current_session_lock_total < target_voucher_lock - Decimal('0.01'):
                    # Bounce
                    request.session.pop("applied_voucher", None)
                    request.session.modified = True
                    if request.headers.get("HX-Request"):
                        response = HttpResponse(status=200)
                        response["HX-Trigger"] = json.dumps({
                            "errorMssg": {
                                "title": "Voucher Lock Lost｜現金券鎖定已失效",
                                "text": (
                                    "Another cart claimed this voucher balance "
                                    "while you were checking out. Please reapply "
                                    "the voucher or continue without it.<br>"
                                    "在您結帳期間，此現金券金額已被另一個購物車佔用。"
                                    "請重新套用，或直接繼續結帳。"
                                ),
                                "redirect_url": "/carts/cart/",
                            }
                        })
                        return response
                    messages.error(
                        request,
                        "Voucher lock lost to another cart. Please reapply.｜現金券已被另一個購物車佔用，請重新套用。",
                    )
                    return redirect("cart")

                # Same reasoning as place_order()'s Guard 2: get_cash_voucher_balance()
                # subtracts this session's own lock, so comparing target_voucher_lock
                # against it directly fires on every voucher-applied checkout. Add the
                # session's own lock back in so the guard asks "does the wallet, minus
                # OTHER sessions' locks, still cover the requested amount?".
                true_allowed_balance = get_cash_voucher_balance(request) + current_session_lock_total

                if target_voucher_lock > true_allowed_balance:
                    # 🛑 BLOCK FRAUD: The user is trying to double-spend funds held by a pending order!
                    if request.headers.get("HX-Request"):
                        response = HttpResponse(status=200)
                        response["HX-Trigger"] = json.dumps({
                            "errorMssg": {
                                "title": "Insufficient Funds｜現金券餘額不足",
                                "text": "Your remaining voucher balance is currently allocated to an unpaid pending order hold.<br>您的現金券餘額目前已分配至另一筆待付款的保留訂單中，無法重複折抵。",
                                "redirect_url": "/carts/cart"
                            }
                        })
                        return response
                    messages.error(request, "Voucher funds are allocated to another pending order.｜您的現金券金額已分配至另一筆待付款的保留訂單。")
                    return redirect("cart")

            request.session['cached_checkout_form_data'] = form_payload_cache
            request.session.modified = True

            # 🌟 INTERCEPT ENGINE: Check if guest email matches an existing account
            if not user.is_authenticated:
                inputted_email = proforma_invoice_form.cleaned_data.get("email")
                User = get_user_model()
                
                if inputted_email and User.objects.filter(email__iexact=inputted_email).exists():
                    # Preserve their guest session key before the login transition happens
                    request.session["prior_session_key"] = _cart_id(request)
                    request.session["next_url"] = request.path # Resolves to "/carts/checkout/"
                    request.session.modified = True
                    
                    # HTMX response returning a clear login alert prompt instead of processing payment
                    if request.headers.get("HX-Request"):
                        response = HttpResponse(status=200)
                        payload = {
                            "title": "Account Already Exists｜帳號已存在", 
                            "text": "This email is registered. Please log in first to merge your cart.<br>檢測到此電子郵件已註冊會員。請先登入以合併您的購物車並享有會員權益！", 
                            "icon": "info",
                            "redirect_url": "/accounts/login/" 
                        }
                        # If you use SweetAlert via triggers:
                        response["HX-Trigger"] = json.dumps({"triggerLoginPrompt": payload})
                        return response
                    
                    messages.info(request, "Email registered. Please log in.｜該電子郵件已註冊。請先登入以繼續結帳。")
                    return redirect("login") # Replace with your exact login route name

            # ─────────────────────────────────────────────────────────────
            # 🔒 LOCK SYSTEM GATEWAY: Lock the applied coupon code safely
            # ─────────────────────────────────────────────────────────────
            if user.is_authenticated and offer_data.get("offer_code"):
                current_session_key = request.session.session_key or _cart_id(request)
                applied_code = offer_data.get("offer_code").strip().upper()
                
                with transaction.atomic():
                    # 💡 STEP 1: Secure an exclusive row-level database lock on the coupon row immediately.
                    # This serializes multi-tab requests and forces concurrent attempts to queue up cleanly.
                    up_perk = UserPerk.objects.select_for_update().filter(
                        user=user, 
                        unique_code=applied_code, 
                        is_used=False
                    ).first()
                    
                    if up_perk:
                        fifteen_minutes_ago = timezone.now() - timezone.timedelta(minutes=PERK_LOCK_MINUTES)
                        
                        # 💡 STEP 2: Safe In-Memory Validation Pass.
                        # Verify if a different session holds an unexpired lock on this specific row.
                        is_locked_by_other = (
                            up_perk.is_locked and 
                            up_perk.locked_at and 
                            up_perk.locked_at >= fifteen_minutes_ago and 
                            up_perk.locked_by_session != current_session_key
                        )

                        if is_locked_by_other:
                            # 🛑 BLOCK EXPLOIT: Send an immediate response telling the user the code is busy
                            if request.headers.get("HX-Request"):
                                response = HttpResponse(status=200)
                                response["HX-Trigger"] = json.dumps({
                                    "errorMssg": {
                                        "title": "Coupon Currently Engaged｜優惠碼已被佔用",
                                        "text": "This offer code is currently being used in another active checkout session. Please cancel or complete that session first.<br>該優惠碼目前正於另一個視窗結帳中。請先關閉或完成該視窗的交易，或等待15分鐘解鎖後再試。",
                                        "redirect_url": "/carts/cart/"
                                    }
                                })
                                return response
                            messages.error(request, "This code is currently locked in another session.｜該優惠碼正於另一個視窗結帳中。")
                            return redirect('cart')
                    
                        # 💡 STEP 3: Self-Preservation Override Check.
                        # Only write to the database if the lock is actually new or has expired.
                        # This stops page refreshes from resetting the 15-minute countdown clock.
                        is_lock_expired_or_new = (
                            not up_perk.is_locked or 
                            not up_perk.locked_at or 
                            up_perk.locked_at < fifteen_minutes_ago
                        )
                        
                        if is_lock_expired_or_new or up_perk.locked_by_session != current_session_key:
                            up_perk.is_locked = True
                            up_perk.locked_at = timezone.now()
                            up_perk.locked_by_session = current_session_key
                            up_perk.save(update_fields=['is_locked', 'locked_at', 'locked_by_session'])
                            print(f"🔒 [Lock System] Coupon {applied_code} successfully secured for session: {current_session_key}")

            try:
                proforma_invoice = ProformaInvoice.objects.filter(cart=cart).order_by('-updated_at').first()
                
                if proforma_invoice and proforma_invoice.is_ordered:
                    proforma_invoice.cart = None
                    proforma_invoice.save()
                    proforma_invoice = None 

                if display_mode in ["EPRODUCT_ONLY", "VOUCHER_ONLY"]:
                    cleaned_country = "XX"
                    cleaned_state = "Digital"
                else:
                    cleaned_country = country if country else proforma_invoice_form.cleaned_data.get('country')
                    cleaned_state = state if state else proforma_invoice_form.cleaned_data.get('state_province_region')

                field_mapping_defaults = {
                    "user": user if user.is_authenticated else None,
                    "display_mode": display_mode,
                    "email": proforma_invoice_form.cleaned_data.get("email"),
                    "recipient_first_name": proforma_invoice_form.cleaned_data.get("recipient_first_name"),
                    "recipient_last_name": proforma_invoice_form.cleaned_data.get("recipient_last_name"),
                    "recipient_mobile_area": proforma_invoice_form.cleaned_data.get("recipient_mobile_area"),
                    "recipient_mobile_number": proforma_invoice_form.cleaned_data.get("recipient_mobile_number"),
                    "address_line_1": proforma_invoice_form.cleaned_data.get("address_line_1"),
                    "address_line_2": proforma_invoice_form.cleaned_data.get("address_line_2"),
                    "city": proforma_invoice_form.cleaned_data.get("city"),
                    "state_province_region": cleaned_state,
                    "country": cleaned_country,
                    "postal_code": proforma_invoice_form.cleaned_data.get("postal_code"),
                    "recipient_email": proforma_invoice_form.cleaned_data.get("recipient_email"),
                    "gift_message": proforma_invoice_form.cleaned_data.get("gift_message"),
                    "delivery_note": proforma_invoice_form.cleaned_data.get("delivery_note"),
                    "do_not_send_invoice": proforma_invoice_form.cleaned_data.get("do_not_send_invoice"),
                    "destination_tax_id": proforma_invoice_form.cleaned_data.get("destination_tax_id"),
                    "google_place_id": proforma_invoice_form.cleaned_data.get("google_place_id"),
                    "latitude": proforma_invoice_form.cleaned_data.get("latitude"),
                    "longitude": proforma_invoice_form.cleaned_data.get("longitude"),
                    "is_verified_by_google": proforma_invoice_form.cleaned_data.get("is_verified_by_google", False),
                    "cart_total": checkout_info.cart_total,
                    "shipping_cost": checkout_info.shipping_cost,
                    "discount": checkout_info.discount_amount,
                    "tax": checkout_info.tax_amount,
                    "voucher_applied": checkout_info.voucher_applied,
                    "total_due": checkout_info.total_due,
                    "cart_total_foreign": checkout_info.cart_total_foreign,
                    "shipping_cost_amount_foreign": checkout_info.shipping_cost_amount_foreign,
                    "discount_amount_foreign": checkout_info.discount_amount_foreign,
                    "tax_amount_foreign": checkout_info.tax_amount_foreign,
                    "applied_voucher_amount_foreign": checkout_info.applied_voucher_amount_foreign,
                    "total_due_foreign": checkout_info.total_due_foreign,
                    "locked_exchange_rate": checkout_info.locked_exchange_rate,
                    "currency_code": request.COOKIES.get('user_currency', 'HKD'),
                }

                if proforma_invoice:
                    for key, value in field_mapping_defaults.items():
                        setattr(proforma_invoice, key, value)
                    proforma_invoice.save()
                else:
                    proforma_invoice = ProformaInvoice.objects.create(cart=cart, **field_mapping_defaults)
                
                # 1. High-Security Order Number Auto Generation Loop (Sqids Fix)
                if not proforma_invoice.proforma_order_number:
                    sqids = Sqids(min_length=6, alphabet="ABCDEFGHJKLMNPQRSTUVWXYZ23456789")
                    country_prefix = proforma_invoice.country if proforma_invoice.country else "XX"
                    invoice_num = f"{country_prefix}-{sqids.encode([proforma_invoice.id])}"                
                    proforma_invoice.proforma_order_number = invoice_num
                    proforma_invoice.save()
                else:
                    invoice_num = proforma_invoice.proforma_order_number

                # 2. Sync Address Book Configuration Checks for Tracked Locations
                if checkout_info.destination_source == "ADDRESS_BOOK" and checkout_info.address_id:
                    address_record = Address.objects.filter(id=checkout_info.address_id).first()
                    if address_record:
                        proforma_invoice.is_default_address = address_record.is_default
                        proforma_invoice.save()

                # 🎯 3. CONTEXT-AWARE ADDRESS PERSISTENCE ENGINE (UPGRADE MODULE)
                if user.is_authenticated and proforma_invoice_form.cleaned_data.get('save_to_address_book'):
                    if display_mode in ["PHYSICAL", "PHYSICAL_AND_VOUCHER"]:
                        user_profile, _ = UserProfile.objects.get_or_create(user=user)
                        
                        # Determine baseline default constraints for new cards
                        has_preexisting_default = Address.objects.filter(profile=user_profile, is_default=True).exists()
                        target_default_flag = False if has_preexisting_default else True

                        # ─────────────────────────────────────────────────────────
                        # 🔄 JOURNEY (i): User checked out using a Saved Address Card ➔ UPDATE EXISTING
                        # ─────────────────────────────────────────────────────────
                        if checkout_info.destination_source == "ADDRESS_BOOK" and checkout_info.address_id:
                            # Fetch the exact existing address row owned by this specific member profile
                            address_record = Address.objects.filter(id=int(checkout_info.address_id), profile=user_profile).first()
                            
                            if address_record:
                                # Surgically overwrite fields on the existing row instance
                                address_record.recipient_first_name = proforma_invoice.recipient_first_name
                                address_record.recipient_last_name = proforma_invoice.recipient_last_name
                                address_record.mobile_area = proforma_invoice.recipient_mobile_area
                                address_record.mobile_number = proforma_invoice.recipient_mobile_number
                                address_record.address_line_1 = proforma_invoice.address_line_1
                                address_record.address_line_2 = proforma_invoice.address_line_2
                                address_record.city = proforma_invoice.city
                                address_record.state_province_region = proforma_invoice.state_province_region
                                address_record.country = proforma_invoice.country
                                address_record.postal_code = proforma_invoice.postal_code
                                address_record.google_place_id = proforma_invoice.google_place_id
                                address_record.latitude = proforma_invoice.latitude
                                address_record.longitude = proforma_invoice.longitude
                                address_record.save()
                                print(f"🔄 ADDRESS BOOK UPGRADE: Successfully updated existing card ID {address_record.id}")

                        # ─────────────────────────────────────────────────────────
                        # ✨ JOURNEY (ii): User checked out via Dropdown Destinations ➔ CREATE NEW
                        # ─────────────────────────────────────────────────────────
                        else:
                            new_address = Address.objects.create(
                                profile=user_profile,
                                recipient_first_name=proforma_invoice.recipient_first_name,
                                recipient_last_name=proforma_invoice.recipient_last_name,
                                mobile_area=proforma_invoice.recipient_mobile_area,
                                mobile_number=proforma_invoice.recipient_mobile_number,
                                address_line_1=proforma_invoice.address_line_1,
                                address_line_2=proforma_invoice.address_line_2,
                                city=proforma_invoice.city,
                                state_province_region=proforma_invoice.state_province_region,
                                country=proforma_invoice.country,
                                postal_code=proforma_invoice.postal_code,
                                google_place_id=proforma_invoice.google_place_id,
                                latitude=proforma_invoice.latitude,
                                longitude=proforma_invoice.longitude,
                                is_default=target_default_flag
                            )
                            print(f"✨ ADDRESS BOOK SAVE: Generated fresh entry card ID {new_address.id}")

                # 4. Process Unified HTMX AJAX Redirect Routing
                if request.headers.get("HX-Request"):
                    response = render(request, 'store/checkout.html', {'proforma_invoice_form': proforma_invoice_form})
                    response["HX-Redirect"] = f"/carts/place_order/{invoice_num}/"
                    return response
                    
                return redirect("place_order", proforma_invoice_no=invoice_num)
        
            except Exception as e:
                print(f"Checkout system processing failure: {str(e)}")
                messages.error(request, "Execution Exception.｜系統錯誤，請稍後再試")

        else:
            # 🎯 DETAILED DEBUG LAYER: Print out the exact failures directly to your terminal screen
            print("\n==================================================")
            print("❌ FORM VALIDATION FAILED!")
            print("Display Mode:", display_mode)
            print("Raw POST Data:", dict(request.POST))
            print("Cleaned Data up to failure:", proforma_invoice_form.cleaned_data)
            print("Explicit Errors Matrix:")
            for field, error_list in proforma_invoice_form.errors.items():
                print(f"   👉 Field [{field}]: {error_list}")
            print("==================================================\n")

            if 'cached_checkout_form_data' in request.session:
                del request.session['cached_checkout_form_data']
                request.session.modified = True

            error_promoted = False
            for field, error_list in proforma_invoice_form.errors.items():
                for error in error_list:
                    # Capture custom string exceptions (like our MX domain error)
                    messages.error(request, f"{error}")
                    error_promoted = True
                    break # Grab the primary blocker error message per field
                if error_promoted:
                    break # Avoid flooding the view viewport with too many alert panels at once
            
            if not error_promoted:
                messages.error(request, "Please check input details.｜請確認填寫內容")

    # -------------------------------------------------------------
    # 3. GET INITIAL VIEW SETUP LIFECYCLE
    # -------------------------------------------------------------
    elif request.method == "GET":
        print("GET REQUEST")
        cached_data = request.session.get('cached_checkout_form_data', None)
        # cached_data:  {
        #     'email': 'gogocfa@yahoo.co.jp', 
        #     'recipient_first_name': None, 
        #     'recipient_last_name': None, 
        #     'recipient_mobile_area': '', 
        #     'recipient_mobile_number': None, 
        #     'address_line_1': None, 
        #     'address_line_2': None, 
        #     'city': None, 
        #     'state_province_region': '', 
        #     'postal_code': None, 
        #     'recipient_email': None, 
        #     'gift_message': '', 
        #     'delivery_note': '', 
        #     'do_not_send_invoice': False
        # }
        
        if cached_data:
            # ─────────────────────────────────────────────────────────────
            # 🔍 THE ADDRESS DRIFT DETECTION GATE
            # ─────────────────────────────────────────────────────────────
            # If an address instance exists, cross-reference its key tracking values 
            # against the cached session dictionary to verify accuracy.
            if address:
                # Safely normalize values to handle None vs. empty string comparisons
                drift_detected = (
                    (cached_data.get('address_line_1') or '').strip() != (address.address_line_1 or '').strip() or
                    (cached_data.get('address_line_2') or '').strip() != (address.address_line_2 or '').strip() or
                    (cached_data.get('city') or '').strip() != (address.city or '').strip() or
                    (cached_data.get('state_province_region') or '').strip() != (state or '').strip() or
                    (cached_data.get('country') or '').strip() != (country or '').strip()
                )
                
                if drift_detected:
                    print("♻️ [Address Drift Caught] User amended their destination profile in Cart. Purging stale form cache.")
                    # Wipe out the old cached data so the fallback initial_data block triggers automatically
                    cached_data = None
                    request.session.pop('cached_checkout_form_data', None)
                    request.session.modified = True

        # ─────────────────────────────────────────────────────────────
        # FORM INITIALIZATION & RENDERING CONTROLLERS
        # ─────────────────────────────────────────────────────────────
        # If cache is valid and matching, use it. Otherwise, populate fresh from DB!
        if cached_data:
            print("✅ [Form Loader] Utilizing verified matching session cached_data.")
            proforma_invoice_form = ProformaInvoiceForm(initial=cached_data, display_mode=display_mode)
        else:
            print("📦 [Form Loader] Cache missing or cleared. Initializing fresh initial_data from primary Address model.")
            initial_data = {
                "email": user.email if user.is_authenticated else None,
                "recipient_first_name": address.recipient_first_name if address else None,
                "recipient_last_name": address.recipient_last_name if address else None,
                "recipient_mobile_area": address.mobile_area if address else None,
                "recipient_mobile_number": address.mobile_number if address else None,
                "address_line_1": address.address_line_1 if address else None,
                "address_line_2": address.address_line_2 if address else None,
                "city": address.city if address else None,
                "state_province_region": state,
                "country": country,
                "postal_code": address.postal_code if address else None,
                "google_place_id": address.google_place_id if address else checkout_info.address_id,
                "latitude": address.latitude if address else None,
                "longitude": address.longitude if address else None,
                "is_verified_by_google": True if address else False,            
            }
            proforma_invoice_form = ProformaInvoiceForm(initial=initial_data, display_mode=display_mode)
            print("initial_data: ", initial_data)

    # 💡 FALL-THROUGH SAFETY POINT: If the POST form fails validation,
    # execution skips the "else:" block below and moves straight to widget attributes styling and rendering.
    # -------------------------------------------------------------
    # 4. MUTUAL WIDGET FORMATTING & RENDER FALLBACK
    # -------------------------------------------------------------
    if "country" in proforma_invoice_form.fields:
        proforma_invoice_form.fields["country"].widget.attrs["readonly"] = True
        # Strip DaisyUI's inner box styling. Let the parent label handle the border/background.
        proforma_invoice_form.fields["country"].widget.attrs["class"] = "grow font-sans text-xs font-bold \
            bg-transparent border-0 focus:outline-none focus:ring-0 w-full cursor-pointer appearance-none pointer-events-none"

    if "state_province_region" in proforma_invoice_form.fields and country == "CN":
        proforma_invoice_form.fields["state_province_region"].widget.attrs["readonly"] = True
        proforma_invoice_form.fields["state_province_region"].widget.attrs["class"] = "bg-base-200 pointer-events-none"
    
    context = {
        "proforma_invoice_form": proforma_invoice_form,
        "page_title": "Checkout｜結算",
        "cart_items": cart_items,
        "main_title": "Order Form｜訂單訊息",
        "sub_title_1": "Looking forward to seeing you!｜寶貝們期待著早日與您會面！",
        "bread_crumb_1": "首頁｜Home",
        "bread_crumb_2": "Order Details｜訂單訊息",
        "bread_crumb_1_url": "/",
        "bread_crumb_2_url": "/carts/checkout",
        "cart_total_quantity": checkout_info.cart.get_items_count(),
        "cart_total": checkout_info.cart_total,
        "shipping_cost": checkout_info.shipping_cost,
        "discount_amount": checkout_info.discount_amount,
        "voucher_applied": checkout_info.voucher_applied,
        "tax_amount": checkout_info.tax_amount,
        "total_due": checkout_info.total_due,
        "foreign_currency_code": current_currency_code,
        "is_integer": is_integer,
        "foreign_currency_symbol": foreign_currency_symbol,
        "cart_total_foreign": checkout_info.cart_total_foreign,
        "shipping_cost_amount_foreign": checkout_info.shipping_cost_amount_foreign,
        "discount_amount_foreign": checkout_info.discount_amount_foreign,
        "tax_amount_foreign": checkout_info.tax_amount_foreign,
        "applied_voucher_amount_foreign": checkout_info.applied_voucher_amount_foreign,
        "total_due_foreign": checkout_info.total_due_foreign,
        "locked_exchange_rate": checkout_info.locked_exchange_rate,
        "display_mode": display_mode,
        "is_china_order": (country == "CN"),
        "destination_source": checkout_info.destination_source,
        "offer_code_active": offer_data.get("offer_code", ""),
        "offer_discount_amount_active": offer_data.get("discount_amount", "0.00"),
        "offer_discount_amount_foreign_active": offer_data.get("discount_amount_foreign", "0.00"),
    }
    
    _, _, _ = update_total_payable(request, cart)

    def get_session_fx(key, nested_key, fallback_val):
        val = request.session.get(key, {}).get(nested_key, None)
        return val if val is not None else fallback_val

    context.update({
        "physical_products_total_foreign": get_session_fx("shipping_data", "physical_products_total_foreign", context.get("physical_products_total_foreign")),
        "shipping_cost_foreign": get_session_fx("shipping_data", "shipping_cost_foreign", context.get("shipping_cost_foreign")),
        "offer_applied_foreign": get_session_fx("offer_applied", "discount_amount_foreign", context.get("offer_applied_foreign")),
        "voucher_applied_foreign": get_session_fx("applied_voucher", "applied_voucher_amount_foreign", context.get("voucher_applied_foreign")),
    })

    print("checkoutInfo: ", checkout_info)

    return render(request, "store/checkout.html", context)


# @require_POST
# def calculate_tax_duty_api(request):
#     cart = Cart.objects.get(user=request.user)
    
#     # 1. Get destination
#     destination = request.POST.get("destination")
    
#     if destination.isdigit():
#         destination_id = int(destination)
#         address = Address.objects.get(id=destination_id)
#         destination = address.country

#     if any(item[0] == destination for item in (DESTINATIONS_GLOBAL + DESTINATIONS_GREATER_CHINA)):
#         print(f"tax required for {destination}!")
#     else:
#         return HttpResponse(status=204)

#     # 2. Get taxable total (physical products only)
#     taxable_total = cart.get_physical_products_subtotal()

#     # Map country codes to their respective logic
#     TAX_MAP = {
#         'HK': calculate_free_port_tax,
#         'MO': calculate_free_port_tax,
#         'AU': calculate_australia_tax,
#         'NZ': calculate_new_zealand_tax,
#         'SG': calculate_singapore_tax,
#         'MY': calculate_malaysia_tax,
#         'KR': calculate_korea_tax,
#         'JP': calculate_japan_tax,
#         'TW': calculate_taiwan_tax,
#     }

#     # 3. Separate logic for your 9 destinations
#     # This is where you will call your specific backend tax functions later
#     tax_amount = 0
#     duty_amount = 0

#     # Execute the specific function
#     calc_func = TAX_MAP.get(destination)
#     if calc_func:
#         # result = calc_func(taxable_total, ...) # Pass necessary rates/costs
#         # Update your session and return HTMX partial
#         pass
    
#     if destination in ['AU', 'NZ']:
#         # Example: Simplified 10% GST logic
#         tax_amount = taxable_total * Decimal('0.10')
    
#     # 4. Store in session (to match your existing pattern)
#     request.session['tax_handling'] = {
#         "tax_amount": f"{tax_amount:.2f}",
#         "duty_amount": f"{duty_amount:.2f}",
#         "destination_code": destination,
#         "is_calculated": True,
#     }

#     # 5. Return updated summary and unlock checkout button if applicable
#     # We leverage your existing total payable calculation logic
#     return update_total_payable(request, cart) # Returns the OOB summary update


# def get_compliance_fields(request):
#     country_code = request.GET.get('country')
#     context = {}
    
#     if country_code == 'TW':
#         context['label'] = "Taiwan ID / EZ WAY Number｜身分證字號"
#         context['placeholder'] = "e.g. A123456789"
#         context['field_name'] = "destination_tax_id"
#     elif country_code == 'KR':
#         context['label'] = "Korea PCCC｜個人海關通關代碼"
#         context['placeholder'] = "e.g. P123456789012"
#         context['field_name'] = "destination_tax_id"
#     else:
#         return HttpResponse("") # Return nothing for HK, AU, etc.

#     return render(request, 'store/partials/compliance_field_snippet.html', context)
