# carts/utils.py
import math
import re
from decimal import Decimal, InvalidOperation
from accounts.data import DESTINATIONS_GLOBAL, INTEGER_CURRENCIES, DESTINATIONS_GREATER_CHINA, DESTINATIONS_MAINLAND_CHINA, CURRENCY_SYMBOL, CURRENCIES
from core.currency import (
    quantize_amount,
    format_fx_value,
    foreign_symbol,
    foreign_format,
)
from core.policies import RATE_LOCK_HOURS, PERK_LOCK_MINUTES
from accounts.models import Address, CustomerVoucher, Perk, CustomerVoucher, UserPerk
from .models import ShippingCharge, CartItem
from store.models import ProductVariation
from carts.models import ProformaInvoice
import json
from django.shortcuts import render
from django.contrib.humanize.templatetags.humanize import intcomma
from django.template.defaultfilters import floatformat
from django.template.loader import render_to_string
from django.http import HttpResponse
from django.db.models import F, Sum, Q
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync
from decimal import Decimal, ROUND_HALF_UP
from orders.utils import (
    get_current_rate,
    line_participates_in_platform_perk,
    compute_perk_discount_base,
    compute_perk_min_spend_figure,
)
from django.utils import timezone
import time
from datetime import timedelta
from accounts.evaluators import PerkEvaluator
from django.db import transaction
import socket
from django.core.exceptions import ValidationError
import logging
logger = logging.getLogger(__name__)


def clean_decimal(val):
    """Safely normalizes raw mixed text input variables into Decimals."""
    if not val:
        return Decimal('0.00')
    try:
        return Decimal(str(val).replace(",", ""))
    except (ValueError, TypeError):
        return Decimal('0.00')


def round_up_to_nearest_unit(number, unit):
    """
    Round up to the next multiple of the given unit
    """
    division_result = number / unit
    if division_result % unit != 0:
        division_result = math.ceil(division_result)
    
    return division_result * unit


def get_available_services(method, region, destination_id):
    if method == 'dropdown':
        if region == 'china':
            available_services = ShippingCharge.objects.filter(zone=destination_id, is_active=True)
        else:
            available_services = ShippingCharge.objects.filter(country_code=destination_id, is_active=True)
    elif method == 'saved_address':
        address = Address.objects.get(id=destination_id)
        if address.country == "CN":
            province = address.state_province_region
            available_services = ShippingCharge.objects.filter(zone=province, is_active=True)
        else:
            country = address.country
            available_services = ShippingCharge.objects.filter(country_code=country, is_active=True)

    return available_services


def calculate_shipping_cost(request, physical_items, available_services):
    total_standard_shipping_charge = Decimal(0)
    total_economy_shipping_charge = Decimal(0)
    single_package_items = []
    bulk_package_items = []
    
    # sort out SINGLE_package or BULK_package
    for item in physical_items:
        quantity = int(item.quantity)
        product_variation = ProductVariation.objects.get(id=item.product_variation.pk)
        if not product_variation.with_shipping:
            if product_variation.single_pack:
                single_package_items.append([product_variation, quantity])
            else:
                bulk_package_items.append([product_variation, quantity])

    # calculate costs - SINGLE packages
    if len(single_package_items) > 0:
        total_single_package_standard_charge = Decimal(0)
        total_single_package_economy_charge = Decimal(0)
        for item in single_package_items:
            single_package_charges = single_package_shipping_cost_selection(item, available_services)
            single_package_standard_charge = single_package_charges["standard_cost"]["total_charge"]
            single_package_economy_charge = single_package_charges["economy_cost"]["total_charge"]
            if single_package_standard_charge is not None:
                total_standard_shipping_charge += single_package_standard_charge
                total_single_package_standard_charge += single_package_standard_charge
            if single_package_economy_charge is not None:
                total_economy_shipping_charge += single_package_economy_charge
                total_single_package_economy_charge += single_package_economy_charge

    # calculate costs - BULK packages
    if len(bulk_package_items) > 0:
        bulk_package_charges = bulk_package_shipping_cost_selection(bulk_package_items, available_services, 2000)
        bulk_package_standard_charge = bulk_package_charges["standard_cost"]["total_charge"]
        bulk_package_economy_charge = bulk_package_charges["economy_cost"]["total_charge"]

        if bulk_package_standard_charge is not None:
            total_standard_shipping_charge += bulk_package_standard_charge
        if bulk_package_economy_charge is not None:
            total_economy_shipping_charge += bulk_package_economy_charge

    shipping_charge = min(total_standard_shipping_charge, total_economy_shipping_charge) \
                         if total_standard_shipping_charge != 0 \
                         and total_economy_shipping_charge != 0 \
                         else max(total_standard_shipping_charge, total_economy_shipping_charge)
    print("caluclated shipping cost: ", shipping_charge)
    return shipping_charge


def single_package_shipping_cost_selection(item, services):
    standard_cost_selection = []
    economy_cost_selection = []
    standard_cost = Decimal(0)
    economy_cost = Decimal(0)

    for service in services:
        # if LARGE package, exclude the for_small_package services (skip calculation)
        if item[0].weight > 2000 and service.for_small_package:
            continue

        min_charge_weight = service.min_charge_weight
        extra_weight = round_up_to_nearest_unit((item[0].weight - min_charge_weight), service.add_cost_weight)
        if extra_weight < 0:
            extra_weight = 0
        min_charge = service.min_charge
        extra_charge = service.add_cost_unit_price * Decimal(str(extra_weight).replace(",", "")) / service.add_cost_weight
        total_charge_per_unit = min_charge + extra_charge + service.other_fee
        total_charge = total_charge_per_unit * item[1]
        charge_info = {
            "service": service,
            "total_charge": total_charge,
        }
        if service.is_standard or service.is_express:
            standard_cost_selection.append(charge_info)
        elif service.is_economical:
            economy_cost_selection.append(charge_info)
        print(service, ", single_package_total_charge: ", total_charge)
    
    # STANDARD
    if len(standard_cost_selection) > 0:
        standard_cost = min(standard_cost_selection, key=lambda _item: _item["total_charge"])
    elif len(standard_cost_selection) == 0:
        standard_cost = {"service": None, "total_charge": None,}

    # ECONOMY
    if len(economy_cost_selection) > 0:
        economy_cost = min(economy_cost_selection, key=lambda _item: _item["total_charge"])
    elif len(economy_cost_selection) == 0:
        economy_cost = {"service": None, "total_charge": None,}

    return {"standard_cost": standard_cost, "economy_cost": economy_cost}


def bulk_package_shipping_cost_selection(bulk_package_items, available_services, weight_threshold):
    standard_cost_selection = []
    economy_cost_selection = []
    standard_cost = Decimal(0)
    economy_cost = Decimal(0)
    total_weight = 0
    for item in bulk_package_items:
        total_weight += item[0].weight * item[1]

    full_package_num = total_weight // weight_threshold
    last_package_weight = total_weight % weight_threshold

    for service in available_services:
        # If less than 2kg, ONE package ONLY
        if total_weight <= weight_threshold:
            extra_weight = round_up_to_nearest_unit((total_weight - service.min_charge_weight), service.add_cost_weight)
            if extra_weight < 0:
                extra_weight = 0
            min_charge = service.min_charge
            extra_charge = service.add_cost_unit_price * Decimal(str(extra_weight).replace(",", "")) / service.add_cost_weight
            total_charge = min_charge + extra_charge + service.other_fee
        else:
        # If more than ONE package is needed (total_weight > 2kg)
            # if service is for small packages < 2kg
            if service.for_small_package:
                extra_weight = weight_threshold - service.min_charge_weight
                single_full_package_charge = service.min_charge + service.add_cost_unit_price * Decimal(str(extra_weight).replace(",", "")) / service.add_cost_weight + service.other_fee
                total_full_package_charge = single_full_package_charge * full_package_num
                # LAST package
                if last_package_weight > 0:
                    last_package_extra_weight = round_up_to_nearest_unit(last_package_weight, service.add_cost_weight)
                last_package_charge = service.min_charge + service.add_cost_unit_price * Decimal(str(last_package_weight).replace(",", "")) / service.add_cost_weight + service.other_fee

                total_charge = total_full_package_charge + last_package_charge
            else:
                extra_weight = round_up_to_nearest_unit((total_weight - service.min_charge_weight), service.add_cost_weight)
                total_charge = service.min_charge + service.add_cost_unit_price * Decimal(str(extra_weight).replace(",", "")) / service.add_cost_weight + service.other_fee
        
        charge_info = {
            "service": service,
            "total_charge": total_charge,
        }
        if service.is_standard or service.is_express:
            standard_cost_selection.append(charge_info)
        elif service.is_economical:
            economy_cost_selection.append(charge_info)
        print(service, ", bulk_package_total_charge: ", total_charge)
    
    # STANDARD
    if len(standard_cost_selection) > 0:
        standard_cost = min(standard_cost_selection, key=lambda _item: _item["total_charge"])
    elif len(standard_cost_selection) == 0:
        standard_cost = {"service": None, "total_charge": None,}

    # ECONOMY
    if len(economy_cost_selection) > 0:
        economy_cost = min(economy_cost_selection, key=lambda _item: _item["total_charge"])
    elif len(economy_cost_selection) == 0:
        economy_cost = {"service": None, "total_charge": None,}

    return {"standard_cost": standard_cost, "economy_cost": economy_cost}


def htmx_invalid_offer_response(request, title, text, icon="error"):
    response = render(request, 'store/partials/offer_input.html', {})
    response['HX-Trigger'] = json.dumps({
        "errorMssg": {  # Ensure this matches your JS event listener
            "title": title,
            "text": text,
            "icon": icon
        }
    })
    return response


def htmx_invalid_offer_update_response(request, title, text, icon="error"):
    offer_input_html = render_to_string('store/partials/offer_input.html', {}, request=request)
    trigger_data = {  # Ensure this matches your JS event listener
        "title": title,
        "text": text,
        "icon": icon
    }
    return offer_input_html, trigger_data


def handle_perk_status(request, status, cart, code, perk, formatted_min_spend, offer_context=None):
    match status:
        case "REQUIRES_AUTHENTICATION":
            return htmx_invalid_offer_response(request, "Member Exclusive｜會員專屬限定", "This offer code is only available for registered members.<br>此優惠碼僅限註冊會員使用，請先登入或註冊以套用優惠。")

        case "VALID" if compute_perk_min_spend_figure(cart, perk) < Decimal(str(perk.safe_min_spending).replace(",", "")):
            return htmx_invalid_offer_response(request, "Minimum Spend (Excl. Voucher Items) Not Met\n未達最低消費金額(現金禮券除外)", f"Sorry, this offer requires a minimum spending of CNY { formatted_min_spend }. Please add more items to your cart to qualify.<br>很抱歉，此優惠需消費滿 { formatted_min_spend } 元方可使用。請再多選購一些商品以符合資格。")
        
        case "OUT_OF_STOCK":
            return htmx_invalid_offer_response(request, "Limit Reached\n優惠名額已滿", "All available offers have been claimed.<br>此優惠名額已滿，感謝您的支持。")
        
        case "ALREADY_USED":
            return htmx_invalid_offer_response(request, "Already Redeemed\n此優惠碼已使用", "This promo code has already been used.<br>您已使用過此優惠碼。")
        
        case "NO_DOB_DATA":
            return htmx_invalid_offer_response(request, "Missing birthday information\n缺少您的生日資訊", "We don’t have your birthday data, so this promo cannot be applied.<br>我們沒有您的生日資料，因此無法套用此優惠。")

        case "FEMALE_ONLY" :
            return htmx_invalid_offer_response(request, "Ladies only\n女士專屬限定", "This promo code is only available for female members.<br>此優惠碼僅限女性會員使用。")
        
        case "EXPIRED" | "THIS_BIRTHDAY_PERK_EXPIRED" | "NEW_MEMBER_PERK_EXPIRED" | "THIS_ANNIVERSARY_PERK_EXPIRED":
            return htmx_invalid_offer_response(request, "Offer Epxired\n優惠已過期", "Sorry, this offer has expired.<br>抱歉！您輸入的優惠碼已過期。")

        case "RESERVED_BY_OTHER":
            return htmx_invalid_offer_response(
                request,
                "Offer in Use｜此優惠正在其他視窗中使用",
                "This offer is already applied in another checkout window for your "
                "account. Close that tab, or wait a few minutes for the hold to "
                "expire.<br>此優惠已在您的其他結帳視窗中使用。請關閉其他視窗，或等待幾分鐘後重試。",
            )

        case "GENDER_CHANGE_LOCKOUT":
            return htmx_invalid_offer_response(
                request,
                "Profile Locked｜個人檔案已鎖定",
                "This offer is no longer available because your profile gender "
                "has been changed too many times. Please contact support.<br>"
                "由於您的個人檔案性別已被多次更改，此優惠已無法使用，請聯繫客服。",
            )

        case "VALID": 
        # 1. 🔒 HARDEN CALCULATIONS: Explicitly cast parameters to Decimals to clear floating point drift
            discount_type = perk.discount_type
            discount_rate_or_amount = Decimal(str(perk.discount_value).replace(",", ""))
            cart_base_total = compute_perk_discount_base(cart, perk)
            if discount_type == 'percentage':
                discount_amount = cart_base_total * discount_rate_or_amount / Decimal('100')
            elif discount_type == 'fixed_amount':
                discount_amount = min(discount_rate_or_amount, cart_base_total)
            else:
                discount_amount = Decimal('0.00')

            is_integer, currency_code = get_currency_format(request)
            rate = _get_rate_for_request(request, currency_code)
            fx_offer = quantize_amount(discount_amount * rate, currency_code)

            # 2. 💡 THE FIX: Map 'is_oob': True to trigger the template's dynamic hx-swap-oob attribute!
            context = {
                'active_code': code, 
                'perk_code': perk.code, 
                'discount': intcomma(f"{discount_amount:.2f}"),
                'offer_applied_foreign': format_fx_value(fx_offer, currency_code),
                'foreign_currency_symbol': CURRENCY_SYMBOL.get(currency_code, '$'),
                'is_integer': is_integer,
                'is_oob': True  # <-- Direct target structural flag enforcer
            }
            
            # This now successfully compiles with the necessary hx-swap-oob="true" outer block string!
            offer_wrapper_oob = render_to_string('store/partials/offer_active.html', context, request=request)

            # 3. Build side panel summary table metrics indicators
            foreign_currency_symbol = CURRENCY_SYMBOL.get(currency_code, '$')
            formatted_foreign = format_fx_value(fx_offer, currency_code)
            
            pricing_oob = f'''
                <span id="summary-discount" hx-swap-oob="true">¥ ({intcomma(f"{discount_amount:.2f}")})</span>
                <span id="discount_amount_foreign" hx-swap-oob="true">{ foreign_currency_symbol } ({ formatted_foreign })</span>
            '''

            # 4. Save accurate quantized variables securely inside the user session cache maps
            request.session["offer_applied"] = {
                "offer_code": code,
                "discount_amount": intcomma(f"{discount_amount:.2f}"),
                "discount_amount_foreign": formatted_foreign,
            }
            request.session.modified = True

            # 5. Append remaining layouts to run calculation ripple effects seamlessly
            voucher_oob = update_applied_voucher(request, cart)
            total_oob, amount, amount_foreign = update_total_payable(request, cart)

            # 6. Combine and serve safely as an isolated OOB block response
            final_payload = offer_wrapper_oob + pricing_oob + voucher_oob + total_oob

            broadcast_cart_change(request)
            return HttpResponse(final_payload)
            
        case _:
            return htmx_invalid_offer_response(request, "Invalid", "Error status matching case pattern.")


def _participation_exclusion_reason_en(line, perk):
    """
    Human-readable reason for the first failing gate of
    line_participates_in_platform_perk.

    Mirrors that function's gate order exactly. If a gate is added or
    reordered in the predicate, it must be added or reordered here too,
    or the cart badge tooltip will disagree with the badge's own
    participates/not-eligible decision.

    Returns a short English string (the template wraps it into a
    bilingual badge title). Returns "Not eligible" as a defensive
    fallback so the title= attribute is never blank.
    """
    variation = line.product_variation
    if variation is None:
        return "Item no longer available"

    if (variation.platform_commission_pct or Decimal('0.00')) <= Decimal('0.00'):
        return "Zero commission — platform earns nothing on this SKU"

    if variation.original_price and variation.price < variation.original_price:
        return "On artisan sale — excluded from platform campaigns (Semantics A)"

    if perk.enrolment_mode == Perk.EnrolmentMode.OPT_IN_BY_ARTISAN:
        # We already know line_participates returned False, so we only
        # need to distinguish "no enrolment row" from "enrolled but
        # after deadline" — those are the only two OPT_IN failure modes.
        from store.models import VariationCampaignEnrolment
        enrolment = (
            VariationCampaignEnrolment.objects
            .filter(variation=variation, perk=perk)
            .first()
        )
        if enrolment is None:
            return "Not enrolled in this campaign"
        if perk.enrolment_deadline and enrolment.enrolled_at > perk.enrolment_deadline:
            return "Enrolment came after the campaign's enrolment deadline"

    return "Not eligible"


def annotate_cart_line_participation(cart_items, perk):
    """
    Per-line participation dict for the cart-line badge (Backlog 61,
    Commit 1b).

    Returns {CartItem.pk: {"participates": bool,
                           "exclusion_reason_en": str | None}}.

    Returns {} immediately when perk is None. That is the "no offer
    applied" case — the badge include's {% if participation %} guard
    renders nothing, no empty span, no whitespace.

    Single source of truth: this helper and the apply_offer pre-check
    both delegate to line_participates_in_platform_perk, so a line
    cannot be "participating" on the cart page and "not participating"
    at apply time. The tooltip reason (via
    _participation_exclusion_reason_en) mirrors the same gate order.

    Per-call cost: one extra VariationCampaignEnrolment lookup per line,
    but ONLY when the perk's enrolment_mode is OPT_IN_BY_ARTISAN and
    the line is not already excluded by commission or artisan sale. At
    cart sizes this is negligible; do not "optimize" it into a bulk
    prefetch without a benchmark, and do not collapse the two helpers —
    the reason string and the predicate must stay separate functions
    so tests can assert they agree.
    """
    if perk is None:
        return {}
    result = {}
    for line in cart_items:
        participates = line_participates_in_platform_perk(line, perk)
        result[line.pk] = {
            "participates": participates,
            "exclusion_reason_en": (
                None if participates
                else _participation_exclusion_reason_en(line, perk)
            ),
        }
    return result


def annotate_cart_line_stock(cart_items):
    """
    Per-line stock / purchasability dict for the cart row (Backlog 62).

    Returns {CartItem.pk: {
        "out_of_stock": bool,     # cannot be purchased at all: not purchasable,
                                  # or stock exhausted and the line holds none
        "unavailable": bool,      # variation/product deactivated/deleted/unpublished
        "available_stock": int,   # compute_available_stock(line.quantity) — the
                                  # "remaining addable" figure
        "at_max": bool,           # line.quantity >= total available (can't add more)
        "line_holds_last": bool,  # stock total == line.quantity (customer holds
                                  # the last unit; not "out of stock" for them)
    }}
    """
    result = {}
    for line in cart_items:
        variation = line.product_variation
        if variation is None:
            result[line.pk] = {
                "out_of_stock": True,
                "available_stock": 0,
                "unavailable": True,
                "at_max": True,
                "line_holds_last": False,
                "total_stock": 0,
            }
            continue
        purchasable = variation.is_purchasable
        available = variation.compute_available_stock(line.quantity)
        raw_available = variation.compute_available_stock(0)  # stock (or 1 for instant)
        at_max = (not variation.is_instant_eproduct) and (line.quantity >= raw_available)
        # "Out of stock" for the customer = not purchasable, OR stock is 0 and
        # they hold nothing. If they hold the last unit (qty == stock), they
        # already secured it — that is not "out of stock" for them, just at_max.
        out_of_stock = (not purchasable) or (raw_available <= 0 and line.quantity <= 0)
        result[line.pk] = {
            "out_of_stock": out_of_stock,
            "available_stock": available,
            "unavailable": not purchasable,
            "at_max": at_max,
            "line_holds_last": (not out_of_stock) and at_max and line.quantity > 0,
            "total_stock": raw_available,
        }
    return result


def stock_error_response(title, text, icon="error"):
    """
    Canonical HTMX refusal for stock / purchasability gates (Backlog 62).

    Returns 204 so the swap target (#product-purchase-panel, the cart
    row, etc.) is left untouched, and fires errorMssg with `text` (not
    `html`) — gotcha 139: main.js listens only for errorMssg and reads
    payload.text. `errorMsg` / `erroMssg` are silent failures.

    Unifies the trigger shape across add_to_cart_htmx, add_wish_to_cart,
    update_cart_item_qty, and checkout()'s bounce so the client listener
    never has to branch on endpoint.
    """
    response = HttpResponse(status=204)
    response['HX-Trigger'] = json.dumps({
        "errorMssg": {
            "title": title,
            "text": text,
            "icon": icon,
        }
    })
    return response


def render_stock_status_oob(item_id, stock_info):
    """
    OOB span for the cart row's Stock line. Mirrors the branches in
    cart_item_row.html so the page-load render and the update_cart_item_qty
    OOB agree.
    """
    if stock_info["unavailable"]:
        inner = '<span class="font-mono font-bold text-error">Unavailable｜已下架</span>'
    elif stock_info["line_holds_last"]:
        inner = '<span class="font-mono font-bold text-warning">Last Unit in Cart｜已保留最後庫存</span>'
    elif stock_info["out_of_stock"]:
        inner = '<span class="font-mono font-bold text-error">Out of Stock｜缺貨</span>'
    else:
        inner = (
            f'<span class="font-mono font-bold">'
            f'{stock_info["total_stock"]}｜庫存 · {stock_info["available_stock"]}｜可加'
            f'</span>'
        )
    return (
        f'<span id="stock_status_{item_id}" hx-swap-oob="true">'
        f'{inner}</span>'
    )


def htmx_invalid_voucher_response(request, voucher_balance, title, text, icon="error"):
    context = {"cash_voucher_balance": voucher_balance}
    response = render(request, 'store/partials/voucher_input.html', context)
    response['HX-Trigger'] = json.dumps({
        "errorMssg": {
            "title": title,
            "text": text,
            "icon": icon
        }
    })
    return response


def recalculate_cart_totals(cart):
    new_cart_total_count = cart.get_items_count()
    new_cart_grand_total = cart.get_cart_total()
    return new_cart_total_count, new_cart_grand_total


def update_header_cart_summary(request, cart):
    new_cart_total_count, formatted_new_cart_grand_total = recalculate_cart_totals(cart)
    item_str = "Items" if new_cart_total_count > 1 else "Item"

    # Backlog 57: mirror header.html's zero-state render exactly. At
    # count 0 the badge must be invisible (bg-transparent) so removing
    # the last item looks identical to a fresh page load. Above 0, use
    # badge-primary. The cart-update-pop animation class is kept in
    # both branches so the badge still pulses on the transition.
    icon_badge_class = (
        "badge badge-sm indicator-item badge-primary cart-update-pop"
        if new_cart_total_count > 0
        else "badge badge-sm indicator-item bg-transparent text-transparent cart-update-pop"
    )
    header_num_icon_html = (
        f'<span id="cart_count_icon" hx-swap-oob="true" '
        f'class="{icon_badge_class}">{new_cart_total_count}</span>'
    )
    header_qty_html = (
        f'<span id="cart_count" hx-swap-oob="true" '
        f'class="font-mono font-bold text-base-content">'
        f'{new_cart_total_count} {item_str}</span>'
    )
    header_total_html = (
        f'<span id="cart_sub_total" hx-swap-oob="true" '
        f'class="font-mono text-primary text-sm xs:text-base">'
        f'CNY ¥ {formatted_new_cart_grand_total}</span>'
    )

    is_integer, foreign_currency_code = get_currency_format(request)
    clean_cny_str = re.sub(r'[^\d.]', '', str(formatted_new_cart_grand_total))
    foreign_currency_symbol, formatted_foreign = calculate_foreign_amount(request, clean_cny_str)

    if foreign_currency_code == "CNY":
        header_total_foreign_html = (
            f'<span id="cart_sub_total_foreign" hx-swap-oob="true" '
            f'class="font-mono text-[10px] text-base-content/50 block mt-0.5 hidden">'
            f'≈ {foreign_currency_symbol} {formatted_foreign}</span>'
        )
    else:
        header_total_foreign_html = (
            f'<span id="cart_sub_total_foreign" hx-swap-oob="true" '
            f'class="font-mono text-[10px] text-base-content/50 block mt-0.5">'
            f'≈ {foreign_currency_symbol} {formatted_foreign}</span>'
        )

    return "".join([
        header_num_icon_html,
        header_qty_html,
        header_total_html,
        header_total_foreign_html,
    ])


def calculate_foreign_amount(request, cny_amount):
    """
    Convert a CNY amount to the session's display currency.

    Delegates to core.currency.foreign_format so the ROUND_HALF_UP rule
    matches CartItem.get_subtotal_foreign and the product-page display.
    Previously this used Python's format() (banker's rounding), which
    disagreed with get_subtotal_foreign at the .xx5 boundary — a cart
    could show HK$ 98.53 for the line item and HK$ 98.52 for the same
    figure in the summary. See the 2026-11-06 design discussion.
    """
    foreign_currency_code = request.COOKIES.get("user_currency", "HKD")
    foreign_currency_symbol = foreign_symbol(foreign_currency_code)
    locked_rate = _get_rate_for_request(request, foreign_currency_code)
    converted = Decimal(str(cny_amount)) * Decimal(str(locked_rate).replace(",", ""))
    return foreign_currency_symbol, foreign_format(converted, foreign_currency_code)


def get_row_oob(row_id, label_en, label_zh, id_local, id_foreign, amount=0.00, amount_foreign=0.00, symbol="", is_integer=False, show=True):
    """Safely handles price conversions and hands rendering control over to Django templates."""
    try:
        clean_amount = Decimal(str(amount).replace(",", "")) if amount is not None else Decimal("0.00")
    except (ValueError, TypeError, InvalidOperation):
        clean_amount = Decimal("0.00")

    if amount_foreign is not None and show:
        try:
            clean_foreign = Decimal(str(amount_foreign).replace(",", ""))
            val_foreign = f"{intcomma(f'{clean_foreign:.0f}')}" if is_integer else f"{intcomma(f'{clean_foreign:.2f}')}"
        except (ValueError, TypeError, InvalidOperation):
            val_foreign = "0" if is_integer else "0.00"
    else:
        val_foreign = "0" if is_integer else "0.00"

    # Context maps directly to template keywords
    context = {
        'row_id': row_id,
        'label_en': label_en,
        'label_zh': label_zh,
        'id_local': id_local,
        'id_foreign': id_foreign,
        'clean_amount': clean_amount,
        'val_foreign': val_foreign,
        'symbol': symbol,
        'show': show,
    }

    # Render template down to string and remove trailing tabs
    return render_to_string('store/partials/row_oob_template.html', context).strip().replace("\n", "")


def _bank_hold_q(user):
    """
    Shared Q for "is this an un-settled bank-transfer hold with
    vouchers applied?". Used by both the dashboard's
    pending_holds_total aggregate and the L1 in-flight guard in
    force_takeover_voucher. The two must agree — if one gains a
    filter the other lacks, the dashboard and the takeover guard
    will disagree about whether a hold exists, which is the same
    class of bug as the balance-vs-locked_amount gotcha.

    inventory_hold_expiry__gt=now is the time bound: a hold past its
    expiry is no longer in-flight even if check_and_expire_hold has
    not yet fired. order_settled=False is the explicit close: both
    process_order_cancellation (Hold_Pending branch) and
    check_and_expire_hold flip it to True when the hold is closed.
    """
    return Q(
        user=user,
        is_ordered=True,
        payment_method="BANK_TRANSFER",
        inventory_hold_expiry__gt=timezone.now(),
        order_settled=False,
        voucher_applied__gt=0,
    )


def get_cash_voucher_detailed_balance(request):
    if not request.user.is_authenticated:
        return {
            "true_available_balance": Decimal('0.00'),
            "total_wallet_funds": Decimal('0.00'),
            "pending_holds_total": Decimal('0.00'),
        }

    current_session_key = request.session.session_key or ""

    all_vouchers = CustomerVoucher.objects.filter(
        owner=request.user,
        is_used=False,
        balance__gt=0,
    )
    total_wallet_funds = (
        all_vouchers.aggregate(total=Sum('balance'))['total']
        or Decimal('0.00')
    )

    # Available = total wallet minus the sum of locked_amount across
    # ALL rows, regardless of session. Under the locked_amount model,
    # is_locked is a legacy coarse flag — the amount is authoritative.
    total_locked = (
        all_vouchers.aggregate(total=Sum('locked_amount'))['total']
        or Decimal('0.00')
    )
    true_available_balance = max(total_wallet_funds - total_locked, Decimal('0.00'))

    pending_holds_total = ProformaInvoice.objects.filter(
        _bank_hold_q(request.user)
    ).aggregate(total_allocated=Sum('voucher_applied'))['total_allocated'] or Decimal('0.00')

    return {
        "true_available_balance": true_available_balance,
        "total_wallet_funds": total_wallet_funds,
        "pending_holds_total": pending_holds_total,
    }


def get_cash_voucher_balance(request):
    """Fallback wrapper returning a pristine Decimal to keep old global views 100% safe."""
    return get_cash_voucher_detailed_balance(request)["true_available_balance"]


def get_total_wallet_funds(request):
    return get_cash_voucher_detailed_balance(request)["total_wallet_funds"]


def get_cash_voucher_pending_holds_total(request):
    return get_cash_voucher_detailed_balance(request)["pending_holds_total"]


def update_applied_voucher(request, cart):
    if not cart or cart.get_items_count() == 0:
        return ""

    # Pin before get_grand_total_before_voucher reads the rate.
    # update_applied_voucher is called from update_costs_oobs, which
    # runs before update_total_payable — so without this the voucher
    # OOB is one currency behind on the request that follows a switch.
    _, foreign_currency_code = get_currency_format(request)
    _get_rate_for_request(request, foreign_currency_code)

    voucher_applied = Decimal(str(request.session.get("applied_voucher", {}).get("applied_voucher_amount", 0)).replace(",", ""))
    voucher_balance = get_cash_voucher_balance(request)
    new_total_payable, new_total_payable_foreign = get_grand_total_before_voucher(request, cart)
    updated_oob_string = []

    if voucher_applied > 0 and new_total_payable < voucher_applied:
        updated_voucher_context = {'voucher_applied': new_total_payable}
        formatted_new_voucher_applied = intcomma(f"{new_total_payable:.2f}")
        formatted_new_remaining_balance = intcomma(f"{(voucher_balance - new_total_payable):.2f}")

        request.session["applied_voucher"]["applied_voucher_amount"] = str(new_total_payable)
        request.session["applied_voucher"]["applied_voucher_amount_foreign"] = str(new_total_payable_foreign)

        updated_voucher_html = render_to_string('store/partials/voucher_active.html', updated_voucher_context, request=request)
        updated_voucher_oob = f'<div id="voucher-form-wrapper" hx-swap-oob="true" class="w-full">{updated_voucher_html}</div>'
        oob_html_1 = f'<span id="voucher-balance" hx-swap-oob="true" class="badge badge-neutral font-mono text-xs px-2.5 py-2.5 rounded-lg border-none tracking-wide shrink-0">CNY {formatted_new_remaining_balance}</span>'

        foreign_currency_symbol, formatted_voucher_applied_foreign = calculate_foreign_amount(request, new_total_payable)
        oob_html_2 = f'''
            <span id="summary_voucher_applied" hx-swap-oob="true">¥ ({formatted_new_voucher_applied})</span>
            <span id="summary_voucher_applied_foreign" hx-swap-oob="true">{ foreign_currency_symbol } ({formatted_voucher_applied_foreign})</span>
        '''
        updated_oob_string.append(updated_voucher_oob)
        updated_oob_string.append(oob_html_1)
        updated_oob_string.append(oob_html_2)
        final_oob = "".join(filter(None, updated_oob_string))
        return final_oob

    elif not voucher_applied:
        max_voucher_enterable = min(voucher_balance, new_total_payable)
        updated_voucher_context = {"max_voucher_enterable": max_voucher_enterable}
        updated_voucher_html = render_to_string('store/partials/voucher_input.html', updated_voucher_context, request=request)
        updated_voucher_oob = f'<div id="voucher-form-wrapper" hx-swap-oob="true" class="w-full">{updated_voucher_html}</div>'

        return updated_voucher_oob
    
    else:
        return ""


def _lock_vouchers_for_session(user, session_key, amount_to_lock):
    from accounts.models import CustomerVoucher
    from django.db.models import F

    # 🌟 THE SINGLE-SESSION ENFORCEMENT
    # If any row for this user is locked by ANOTHER session, refuse to
    # lock anything here. This forces the caller (refresh_applied_voucher_lock
    # or apply_voucher) to either wait, abandon, or wipe.
    # 
    # We check this OUTSIDE the select_for_update() loop because if we
    # check inside, a race condition could theoretically let two sessions
    # interleave row-grabs.
    other_session_lock_exists = CustomerVoucher.objects.filter(
        owner=user, locked_amount__gt=0
    ).exclude(locked_by_session=session_key).exists()
    
    if other_session_lock_exists:
        return [], Decimal('0.00')

    # Only rows with free balance are candidates.
    candidates = CustomerVoucher.objects.select_for_update().filter(
        owner=user, is_used=False, balance__gt=F('locked_amount'),
    ).order_by('created_date')

    locked = []
    total_locked = Decimal('0.00')
    remaining = Decimal(str(amount_to_lock))
    now = timezone.now()

    for voucher in candidates:
        if remaining <= 0:
            break
        # Skip if locked by another session (Single-Session enforcement)
        if voucher.locked_amount > 0 and voucher.locked_by_session != session_key:
            continue
            
        free_on_row = voucher.balance - voucher.locked_amount
        take = min(free_on_row, remaining)
        
        voucher.is_locked = True
        voucher.locked_at = now
        voucher.locked_by_session = session_key
        voucher.locked_amount += take
        voucher.last_touched_at = now
        voucher.save(update_fields=[
            'is_locked', 'locked_at', 'locked_by_session',
            'locked_amount', 'last_touched_at',
        ])

        total_locked += take
        remaining -= take
        locked.append(voucher)

    return locked, total_locked


def _unlock_vouchers_for_session(user, session_key):
    """
    Release every CustomerVoucher row held by this session. Called from
    reset_voucher, apply_voucher, refresh_applied_voucher_lock, and the
    cart view's Back-navigation self-heal.

    Idempotent: unlocking rows that are not locked is a no-op.

    Clears all five lock fields — including last_touched_at. Gotcha 136:
    every lock-clear must touch is_locked, locked_amount, AND
    last_touched_at. A stale last_touched_at on an unlocked row is
    cosmetic today (the admin's lock_state gate reads locked_amount > 0
    so it renders "—"), but leaving it means the admin's timestamp view
    lies about when the row was last touched, and it is the same class
    of gap that bit CASE B.
    """
    from accounts.models import CustomerVoucher

    CustomerVoucher.objects.filter(
        owner=user, locked_by_session=session_key,
    ).update(
        is_locked=False, locked_at=None, locked_by_session=None,
        locked_amount=Decimal('0.00'),
        last_touched_at=None,
    )
    

def refresh_applied_voucher_lock(request, cart):
    """
    Re-lock CustomerVoucher rows to match the session's applied_voucher
    amount. Called from `cart` view after fresh landing (Fix 3-A block)
    and from `checkout` view before the CheckoutInfo write.

    If the session has no applied voucher, ensures no session-locks
    remain (idempotent unlock — do not wipe locks held by *other*
    sessions).

    NOTE: re-locking on every cart landing resets `locked_at` on rows
    this session already holds. Under the event-based lock model the
    lock duration is indefinite, so the reset is cosmetic, not a
    correctness issue — but it makes the admin's "when did the user
    commit to this amount?" view inaccurate. To preserve the timestamp,
    this function should only *acquire new* locks when the session has
    none, not re-lock on every landing. That is a follow-up; the
    current behavior is safe (no double-spend risk) but noisy.
    """
    if not request.user.is_authenticated:
        return
    session_key = request.session.session_key or ""
    if not session_key:
        return

    applied = request.session.get("applied_voucher", {}) or {}
    amount = Decimal(str(applied.get("applied_voucher_amount", "0")).replace(",", ""))

    if amount <= 0:
        _unlock_vouchers_for_session(request.user, session_key)
        return
    print("refresh_applied_voucher_lock called. Amount:", amount)
    with transaction.atomic():
        _unlock_vouchers_for_session(request.user, session_key)
        locked_rows, total_locked = _lock_vouchers_for_session(
            request.user, session_key, amount,
        )

        # 💡 FIX: If we couldn't lock the full amount (because another
        # session took it), wipe the session's applied voucher.
        if total_locked < amount - Decimal('0.01'):
            request.session.pop("applied_voucher", None)
            request.session.modified = True
            _unlock_vouchers_for_session(request.user, session_key)
            return


def get_grand_total_before_voucher(request, cart):
    """Computes absolute raw transactional limits using numeric Decimals."""
    is_integer, foreign_currency_code = get_currency_format(request)
    rate = _get_rate_for_request(request, foreign_currency_code)

    cart_total_ex_voucher = Decimal(str(cart.get_cart_total_ex_voucher()).replace(",", ""))
    
    shipping_data = request.session.get('shipping_data', {})
    shipping_cost = Decimal(str(shipping_data.get('shipping_cost', '0.00')).replace(",", "")) if shipping_data else Decimal('0.00')
    tax = Decimal(str(request.session.get('tax_amount', '0.00')).replace(",", ""))
    
    discount_data = request.session.get('offer_applied', {})
    discount_amount = Decimal(str(discount_data.get('discount_amount', '0.00')).replace(",", ""))

    # Compute absolute global totals using clean unrounded values
    grand_total_cny = max((cart_total_ex_voucher + shipping_cost + tax) - discount_amount, Decimal('0.00'))
    grand_total_foreign = quantize_amount(grand_total_cny * rate, foreign_currency_code)

    return grand_total_cny, grand_total_foreign


def update_total_payable(request, cart):
    """
    Component-by-Component Summation Ledger.
    Sums up the pre-quantized model subtotals to derive the Grand Total Due.
    This guarantees absolute vertical and horizontal consistency on all page loads!
    """
    if not cart or cart.get_items_count() == 0:
        return "", "0.00", "0"

    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL.get(foreign_currency_code, '$')
    rate = _get_rate_for_request(request, foreign_currency_code)
    
    def get_clean_decimal_from_session(key, nested_key):
        raw_val = request.session.get(key, {}).get(nested_key, 0)
        try:
            return Decimal(str(raw_val).replace(",", ""))
        except (ValueError, TypeError):
            return Decimal("0.00")

    # 1. Fetch unrounded core values straight from your session configurations
    shipping_cny = get_clean_decimal_from_session("shipping_data", "shipping_cost")
    offer_cny = get_clean_decimal_from_session("offer_applied", "discount_amount")
    voucher_applied_cny = get_clean_decimal_from_session("applied_voucher", "applied_voucher_amount")
    
    cny_subtotal = Decimal(str(cart.get_cart_total()).replace(",",""))
    cny_payable = max(cny_subtotal + shipping_cny - offer_cny - voucher_applied_cny, Decimal('0.00'))

    # 2. Extract perfectly aligned subtotals straight from our new model properties
    def clean_model_fx(val_str):
        return Decimal(str(val_str).replace(",", ""))

    fx_physical = clean_model_fx(cart.get_physical_products_subtotal_foreign(foreign_currency_code, rate))
    fx_electronic = clean_model_fx(cart.get_e_products_subtotal_foreign(foreign_currency_code, rate))
    fx_voucher_purchase = clean_model_fx(cart.get_voucher_products_subtotal_foreign(foreign_currency_code, rate))
    
    fx_shipping = quantize_amount(shipping_cny * rate, foreign_currency_code)
    fx_offer = quantize_amount(offer_cny * rate, foreign_currency_code)
    fx_voucher_applied = quantize_amount(voucher_applied_cny * rate, foreign_currency_code)

    # 3. 🎯 COMPUTE THE GRAND TOTAL DUE FROM THE BALANCED ATOMIC PIECES
    fx_payable = (fx_physical + fx_electronic + fx_voucher_purchase + fx_shipping) - fx_offer - fx_voucher_applied
    fx_payable = max(fx_payable, Decimal('0'))

    # 4. Save accurate quantized values back into user session maps safely
    if 'shipping_data' not in request.session:
        request.session['shipping_data'] = {}
    request.session['shipping_data']['shipping_cost_foreign'] = format_fx_value(fx_shipping, foreign_currency_code)
    request.session['shipping_data']['physical_products_total_foreign'] = format_fx_value(fx_physical, foreign_currency_code)
    
    if 'offer_applied' in request.session:
        request.session['offer_applied']['discount_amount_foreign'] = format_fx_value(fx_offer, foreign_currency_code)
    if 'applied_voucher' in request.session:
        request.session['applied_voucher']['applied_voucher_amount_foreign'] = format_fx_value(fx_voucher_applied, foreign_currency_code)
    request.session.modified = True

    formatted_net_total_payable = intcomma(f"{cny_payable:.2f}")
    formatted_net_total_payable_foreign = format_fx_value(fx_payable, foreign_currency_code)

    total_due_html = f'''
        <span id="total_payable_amount" hx-swap-oob="true">¥ {formatted_net_total_payable}</span>
        <span id="total_payable_amount_foreign" style="text-shadow: 2px 2px 0px rgb(244, 252, 1);" hx-swap-oob="true" class="font-mono text-sm min-[576px]:max-[767px]:text-[18px] min-[768px]:max-[960px]:text-[13px] min-[961px]:text-[15px] font-black text-primary tracking-tight block">
            {foreign_currency_symbol} {formatted_net_total_payable_foreign}
        </span>
    '''

    return total_due_html, formatted_net_total_payable, formatted_net_total_payable_foreign


def get_currency_format(request):
    current_currency_code = request.COOKIES.get('user_currency', 'HKD')
    is_integer = True if current_currency_code in INTEGER_CURRENCIES else False
    return is_integer, current_currency_code


def broadcast_cart_change(request):
    """Helper to notify open, dormant tabas to update their UI."""
    try:
        channel_layer = get_channel_layer()
        if not channel_layer:
            return
        if request.user.is_authenticated:
            group_name = f"cart_user_{request.user.id}"
        else:
            # Fallback to session key for guest sessions
            if not request.session.session_key:
                request.session.create()
            group_name = f"cart_session_{request.session.session_key}"
            
        async_to_sync(channel_layer.group_send)(
            group_name,
            {
                "type": "cart_update_message",
                "action": "refresh_cart"
            }
        )
    except Exception as e:
        print(f"WebSocket broadcast skipped: {e}")


def get_or_lock_checkout_rate(request, currency_code):
    """
    Get or lock the latest rate for each user (session).
    Bypasses external lookups for base CNY currency with a strict 1.0000 multiplier.

    Session pin preservation (3f-bis-followup-11): when the requested
    currency differs from the currently-pinned one, we first look for a
    still-valid remembered pin for that currency in
    session['last_pin_per_currency']. If found, we restore it verbatim —
    the same rate and the same locked_at / rate_expiry_timestamp — so a
    user who switches HKD -> JPY -> HKD sees the HKD rate they had
    minutes earlier, not a freshly-fetched one. The remembered pin is
    only honoured while its own expiry is still in the future; an
    expired remembered pin falls through to a fresh fetch.

    The dict is written on every genuine fresh pin (the fresh-fetch path)
    and *backfilled* on the reuse path if the currency is missing from
    the dict. This ensures a session that started life on the old code
    (where the dict didn't exist) will populate the dict on its first
    reuse of a currency, so the next switch-away-and-back can restore it.
    CNY is deliberately not remembered in the dict.
    """
    currency_code = currency_code.upper()  # Ensure consistency

    # 💡 BYPASS RULE FOR BASE CURRENCY
    if currency_code == "CNY":
        request.session['locked_rate'] = "1.0000"
        request.session['locked_at'] = timezone.now().isoformat()
        request.session['locked_currency_code'] = "CNY"

        # Give it the standard 24-hour expiry footprint so JavaScript timers don't crash
        current_time_ms = int(time.time() * 1000)
        request.session['rate_expiry_timestamp'] = current_time_ms + (RATE_LOCK_HOURS * 60 * 60 * 1000)
        request.session.modified = True
        return Decimal("1.0000")

    refresh_needed = False
    locked_rate = request.session.get('locked_rate')
    locked_at = request.session.get('locked_at')
    locked_currency = request.session.get('locked_currency_code')

    if not locked_rate or locked_currency != currency_code:
        refresh_needed = True

    if locked_rate and locked_at:
        lock_time = timezone.datetime.fromisoformat(locked_at)
        if timezone.now() > lock_time + timedelta(hours=RATE_LOCK_HOURS):
            refresh_needed = True

    if refresh_needed:
        # ── 3f-bis-followup-11: try to restore a remembered pin first ──
        current_time_ms = int(time.time() * 1000)
        remembered_pins = request.session.get('last_pin_per_currency', {}) or {}
        remembered = remembered_pins.get(currency_code)

        if remembered and remembered.get('expires_ms', 0) >= current_time_ms:
            request.session['locked_rate'] = remembered['rate']
            request.session['locked_at'] = remembered['locked_at']
            request.session['locked_currency_code'] = currency_code
            request.session['rate_expiry_timestamp'] = remembered['expires_ms']
            request.session.modified = True
            try:
                return Decimal(str(remembered['rate'])).quantize(
                    Decimal('0.0001'), rounding=ROUND_HALF_UP
                )
            except (InvalidOperation, TypeError, ValueError):
                # A corrupt remembered entry must not trap the request.
                # Fall through to a fresh fetch, which will overwrite it.
                logger.error(
                    "get_or_lock_checkout_rate: bad remembered rate %r for %s; refetching",
                    remembered.get('rate'), currency_code,
                )

        new_rate = get_current_rate(
            base_currency_code="CNY", target_currency_code=currency_code
        )
        # Defensive: get_current_rate should never return None after the fix,
        # but if it does, don't take the whole page down.
        if new_rate is None or new_rate <= 0:
            logger.error(
                "get_or_lock_checkout_rate: invalid rate %r for %s; using 1.0",
                new_rate, currency_code,
            )
            new_rate = 1.0

        locked_at_iso = timezone.now().isoformat()
        current_time_ms = int(time.time() * 1000)
        expiry_ms = current_time_ms + (RATE_LOCK_HOURS * 60 * 60 * 1000)

        request.session['locked_rate'] = str(new_rate)
        request.session['locked_at'] = locked_at_iso
        request.session['locked_currency_code'] = currency_code
        request.session['rate_expiry_timestamp'] = expiry_ms

        # ── 3f-bis-followup-11: record this fresh pin in the dict ──
        # Prune expired entries first so the dict stays bounded. The
        # current currency's entry is written on top.
        pruned = {
            code: entry for code, entry in remembered_pins.items()
            if isinstance(entry, dict) and entry.get('expires_ms', 0) >= current_time_ms
        }
        pruned[currency_code] = {
            'rate': str(new_rate),
            'locked_at': locked_at_iso,
            'expires_ms': expiry_ms,
        }
        request.session['last_pin_per_currency'] = pruned
        request.session.modified = True

        locked_rate = Decimal(str(new_rate)).quantize(
            Decimal('0.0001'), rounding=ROUND_HALF_UP
        )
    else:
        # ── 3f-bis-followup-11: Reuse path (no refresh needed) ──
        try:
            locked_rate = Decimal(str(locked_rate)).quantize(
                Decimal('0.0001'), rounding=ROUND_HALF_UP
            )
            
            # Backfill the dict if this currency is missing from it.
            # This catches sessions that started before the dict existed
            # (e.g., across a server restart) so their next switch-away-
            # and-back will correctly restore this pin.
            pins = request.session.get('last_pin_per_currency', {}) or {}
            if locked_currency not in pins:
                pins[locked_currency] = {
                    'rate': str(locked_rate),
                    'locked_at': locked_at,
                    'expires_ms': request.session.get('rate_expiry_timestamp', 0),
                }
                request.session['last_pin_per_currency'] = pins
                request.session.modified = True

        except (InvalidOperation, TypeError, ValueError):
            logger.error(
                "get_or_lock_checkout_rate: bad session rate %r; resetting to 1.0",
                locked_rate,
            )
            request.session['locked_rate'] = "1.0"
            request.session.modified = True
            locked_rate = Decimal("1.0")

    return locked_rate


def _get_rate_for_request(request, currency_code):
    """
    Return the session-pinned rate for currency_code, pinning first if
    this request has not yet pinned one.

    Every foreign-amount helper in this module goes through this — do
    not read session['locked_rate'] directly anywhere below. The old
    pattern (read session, no pin) let a currency switch on one view
    leave the next request's totals one currency behind, because the
    write to session['locked_rate'] happens inside
    get_or_lock_checkout_rate and nothing else. See gotcha 81 and the
    3f-bis-followup-8a design discussion.

    Re-entry is safe: get_or_lock_checkout_rate is idempotent within a
    request (it writes the same session values on every call when the
    pin is current) and cheap when no refresh is needed.

    currency_code is uppercased inside get_or_lock_checkout_rate, so
    callers can pass the request-scoped code (from get_currency_format)
    unchanged. Callers that name their local variable currency_code
    rather than foreign_currency_code (update_offer, update_cart_totals)
    pass that name; the helper accepts either.
    """
    return get_or_lock_checkout_rate(request, currency_code)


def update_shipping_cost(request, cart):
    print("update_shipping_cost triggered")
    if not cart or cart.get_items_count() == 0:
        return "", ""
        
    print("has_physical_items", request.session["has_physical_items"])
    user = request.user if request.user.is_authenticated else None
    shipping_data = request.session.get("shipping_data", {})
    print("shipping_data: ", shipping_data)
    
    physical_cart_items = CartItem.objects.filter(cart=cart, is_active=True, product_variation__product__is_physical=True)
    addresses = Address.objects.filter(profile__user=user) if user else None
    default_address = addresses.filter(is_default=True).first() if user else None
    shipping_html = summary_html = ""

    # Fetch currency format configurations safely
    is_integer, foreign_currency_code = get_currency_format(request)

    # Pin the rate for this request before anything below reads it.
    # update_shipping_cost is called from update_costs_oobs (which
    # does not pin) and update_cart_item_qty (which does not pin), so
    # without this the shipping foreign figure is one currency behind
    # after a switch. See _get_rate_for_request's docstring.
    _get_rate_for_request(request, foreign_currency_code)

    # IF SHIPPING COST WAS CALCULATED PREVIOUSLY
    if shipping_data and shipping_data.get("is_calculated"):
        # If cart still has physical items
        if len(physical_cart_items) > 0:
            available_services = ShippingCharge.objects.filter(pk__in=shipping_data['available_services_pks'])
            raw_new_shipping_cost = calculate_shipping_cost(request, physical_cart_items, available_services)
            formatted = intcomma(f"{raw_new_shipping_cost:.2f}")

            foreign_currency_symbol, raw_foreign_amount = calculate_foreign_amount(request, raw_new_shipping_cost)
            try:
                # Strip out any commas if they were pre-applied inside the helper function
                clean_foreign_decimal = Decimal(str(raw_foreign_amount).replace(',', ''))
            except (ValueError, TypeError):
                clean_foreign_decimal = 0.0
            
            if is_integer:
                # JPY/KRW - safely runs formatting logic on actual parsed decimal numbers
                formatted_foreign = intcomma(f"{clean_foreign_decimal:.0f}")
            else:
                # USD/EUR/HKD - standard decimal layout
                formatted_foreign = intcomma(f"{clean_foreign_decimal:.2f}")
            # -----------------------------------------------------------------
            
            # 4-1. Shipping Cost Badges
            shipping_html = f'<span id="shipping_cost_amount" hx-swap-oob="true" class="font-mono text-xs font-bold text-success">CNY ¥ { formatted }</span>'
            print("shipping_html: ", shipping_html)
            # 4-2. Summary-Shipping Row Modification (Swaps target via get_row_oob)
            summary_html = get_row_oob(
                "shipping_cost_row", "Shipping", "運費",
                id_local="summary-shipping",
                id_foreign="shipping_cost_amount_foreign",
                amount=formatted,
                amount_foreign=formatted_foreign,
                symbol=foreign_currency_symbol,
                is_integer = is_integer,
                show=True
            )

            # Save in session safely
            request.session['shipping_data']['shipping_cost'] = str(formatted)
            request.session['shipping_data']['foreign_currency_symbol'] = foreign_currency_symbol
            request.session['shipping_data']['shipping_cost_foreign'] = str(formatted_foreign)
            request.session.modified = True

        # If cart no longer has physical items
        else:
            foreign_currency_symbol = CURRENCY_SYMBOL[foreign_currency_code]
            request.session.pop('shipping_data', None)
            request.session.modified = True
            shipping_html = """
                <div id="shipping-section-wrapper" hx-swap-oob="true" class="w-full font-sans select-none">
                    <h2 class="text-sm min-[400px]:text-base md:text-[0.85rem] lg:text-base font-bold tracking-tight text-base-content/90 mb-3">
                        Shipping｜配送
                    </h2>
                    <div class="alert alert-info bg-info/5 border border-info/20 shadow-none p-3.5 rounded-xl flex items-center justify-center gap-2">
                        <i class="fa-solid fa-circle-info text-info text-xs shrink-0"></i>
                        <span class="text-[11px] text-info font-medium tracking-wide leading-relaxed text-center">
                            No shipping required for digital products.<br>數位產品無需物流。
                        </span>
                    </div>
                </div>
                <div id="checkout-btn-wrapper" hx-swap-oob="true" class="mt-4 select-none">
                    <a href="/carts/checkout/" id="checkout-btn" hx-boost="true" class="btn btn-success btn-sm btn-block flex items-center justify-between px-4 h-11 min-h-0 text-white rounded-xl shadow-md font-sans tracking-wide transition-all duration-200 hover:scale-[1.01] active:scale-[0.99] hover:opacity-95">
                        <div class="text-left leading-tight">
                            <span class="block font-bold text-xs tracking-wide">Proceed to Checkout</span>
                            <span class="block text-[9px] font-normal opacity-80 mt-0.5">前往結帳</span>
                        </div>
                        <span><i class="fa-solid fa-arrow-right fa-sm"></i></span>
                    </a>

                    <div id="ap-disclaimer-box"></div>
                    
                    <div class="flex justify-around items-center text-base-content/30 my-6 px-4">
                        <i class="fa-brands fa-cc-paypal text-2xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="PayPal"></i>
                        <i class="fa-solid fa-money-bill-transfer text-xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="Bank Transfer"></i>
                        <i class="fa-solid fa-qrcode text-xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="QR Code Payment"></i>
                    </div>
                </div>
            """
            summary_html = get_row_oob(
                "shipping_cost_row", "Shipping", "運費",
                id_local="summary-shipping",
                id_foreign="shipping_cost_amount_foreign",
                amount=None,
                amount_foreign=None,
                symbol=foreign_currency_symbol,
                is_integer = is_integer,
                show=False
            )
    
    # IF NO PHYSICAL ITEMS WERE THERE BEFORE
    elif not request.session.get("has_physical_items"):
        if len(physical_cart_items) > 0:
            shipping_section_context = {
                "cart": cart,
                "addresses": addresses,
                "default_address": default_address,
                "global_destinations": DESTINATIONS_GLOBAL,
                "greater_china_destinations": DESTINATIONS_GREATER_CHINA,
                "mainland_china_destinations": DESTINATIONS_MAINLAND_CHINA,
            }
            rendered_form = render_to_string('store/partials/shipping_section.html', shipping_section_context, request=request) 
            shipping_html = f"""
                <div id="shipping-section-wrapper" hx-swap-oob="true">
                    {rendered_form}
                </div>
            """
            foreign_currency_symbol, raw_foreign_amount = calculate_foreign_amount(request, 0)
            summary_html = get_row_oob(
                "shipping_cost_row", "Shipping", "運費",
                id_local="summary-shipping",
                id_foreign="shipping_cost_amount_foreign",
                amount=0,
                amount_foreign=0,
                symbol=foreign_currency_symbol,
                is_integer = is_integer,
                show=True
            )
        else:
            shipping_html = """
                <div id="shipping-section-wrapper" hx-swap-oob="true" class="w-full font-sans select-none">
                    <h2 class="text-sm min-[400px]:text-base md:text-[0.85rem] lg:text-base font-bold tracking-tight text-base-content/90 mb-3">
                        Shipping｜配送
                    </h2>
                    <div class="alert alert-info bg-info/5 border border-info/20 shadow-none p-3.5 rounded-xl flex items-center justify-center gap-2">
                        <i class="fa-solid fa-circle-info text-info text-xs shrink-0"></i>
                        <span class="text-[11px] text-info font-medium tracking-wide leading-relaxed text-center">
                            No shipping required for digital products.<br>數位產品無需物流。
                        </span>
                    </div>
                </div>
                <div id="checkout-btn-wrapper" hx-swap-oob="true" class="mt-4 select-none">
                    <a href="/carts/checkout/" 
                    id="checkout-btn"
                    hx-boost="true" 
                    class="btn btn-success btn-sm btn-block flex items-center justify-between px-4 h-11 min-h-0 text-white rounded-xl shadow-md font-sans tracking-wide transition-all duration-200 hover:scale-[1.01] active:scale-[0.99] hover:opacity-95">
                        <div class="text-left leading-tight">
                            <span class="block font-bold text-xs tracking-wide">Proceed to Checkout</span>
                            <span class="block text-[9px] font-normal opacity-80 mt-0.5">前往結帳</span>
                        </div>
                        <span><i class="fa-solid fa-arrow-right fa-sm"></i></span>
                    </a>
                    
                    <div id="ap-disclaimer-box"></div>
                    
                    <div class="flex justify-around items-center text-base-content/30 my-6 px-4">
                        <i class="fa-brands fa-cc-paypal text-2xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="PayPal"></i>
                        <i class="fa-solid fa-money-bill-transfer text-xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="Bank Transfer"></i>
                        <i class="fa-solid fa-qrcode text-xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="QR Code Payment"></i>
                    </div>
                </div>


            """
            summary_html = get_row_oob(
                "shipping_cost_row", "Shipping", "運費",
                id_local="summary-shipping",
                id_foreign="shipping_cost_amount_foreign",
                amount=None,
                amount_foreign=None,
                symbol="",
                is_integer = is_integer,
                show=False,
            )
    # IF PHYSICAL ITEMS WERE THERE BEFORE BUT ONLY NOT CALCULATED YET
    elif request.session.get("has_physical_items"):
        if len(physical_cart_items) > 0:
            if shipping_data:
                return "", ""
            else:
                shipping_section_context = {
                    "cart": cart,
                    "addresses": addresses,
                    "default_address": default_address,
                    "global_destinations": DESTINATIONS_GLOBAL,
                    "greater_china_destinations": DESTINATIONS_GREATER_CHINA,
                    "mainland_china_destinations": DESTINATIONS_MAINLAND_CHINA,
                }
                rendered_form = render_to_string('store/partials/shipping_section.html', shipping_section_context, request=request) 
                shipping_html = f"""
                    <div id="shipping-section-wrapper" hx-swap-oob="true">
                        {rendered_form}
                    </div>
                    <button id="checkout-btn" hx-swap-oob="true" class="flex gap-3 btn btn-block btn-disabled opacity-80 cursor-not-allowed h-auto py-2 min-h-0" disabled>
                        <span>Please calculate shipping first<br>請先計算運費</span>
                        <span><i class="fa-solid fa-arrow-up fa-xl"></i></span>
                    </button>
                """
                foreign_currency_symbol, raw_foreign_amount = calculate_foreign_amount(request, 0)
                summary_html = get_row_oob(
                    "shipping_cost_row", "Shipping", "運費",
                    id_local="summary-shipping",
                    id_foreign="shipping_cost_amount_foreign",
                    amount=0,
                    amount_foreign=0,
                    symbol=foreign_currency_symbol,
                    is_integer = is_integer,
                    show=True
                )
        else:
            shipping_html = """
                <div id="shipping-section-wrapper" hx-swap-oob="true">
                    <h2 class="text-[1.25rem] mb-5">Shipping｜配送</h2>
                    <div class="alert alert-info shadow-sm mb-4 justify-center">
                        <span>No shipping required for digital products.<br>數位產品無需物流。</span>
                    </div>
                </div>
                <div id="checkout-btn-wrapper" hx-swap-oob="true" class="mt-4 select-none">
                    <a href="/carts/checkout/" id="checkout-btn" hx-boost="true" class="btn btn-success btn-sm btn-block flex items-center justify-between px-4 h-11 min-h-0 text-white rounded-xl shadow-md font-sans tracking-wide transition-all duration-200 hover:scale-[1.01] active:scale-[0.99] hover:opacity-95">
                        <div class="text-left leading-tight">
                            <span class="block font-bold text-xs tracking-wide">Proceed to Checkout</span>
                            <span class="block text-[9px] font-normal opacity-80 mt-0.5">前往結帳</span>
                        </div>
                        <span><i class="fa-solid fa-arrow-right fa-sm"></i></span>
                    </a>

                    <div id="ap-disclaimer-box"></div>
                    
                    <div class="flex justify-around items-center text-base-content/30 my-6 px-4">
                        <i class="fa-brands fa-cc-paypal text-2xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="PayPal"></i>
                        <i class="fa-solid fa-money-bill-transfer text-xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="Bank Transfer"></i>
                        <i class="fa-solid fa-qrcode text-xl hover:text-base-content/50 transition-colors duration-200 cursor-help" title="QR Code Payment"></i>
                    </div>
                </div>
            """
            summary_html = get_row_oob(
                "shipping_cost_row", "Shipping", "運費",
                id_local="summary-shipping",
                id_foreign="shipping_cost_amount_foreign",
                amount=None,
                amount_foreign=None,
                symbol="",
                is_integer = is_integer,
                show=False
            )

    return shipping_html, summary_html


def update_offer(request, cart):
    """
    Safely scales active promo codes during basket mutations.
    """
    offer_data = request.session.get("offer_applied", {})
    code = offer_data.get("offer_code")
    
    is_integer, currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL.get(currency_code, '$')
    rate = _get_rate_for_request(request, currency_code)

    # If no coupon code is active, return clean empty strings
    if not code:
        return "", "", None

    perk = None
    user = request.user if request.user.is_authenticated else None

    try:
        user_perk = UserPerk.objects.select_related('perk').get(user=user, unique_code=code) if user else None
        if user_perk:
            perk = user_perk.perk
    except UserPerk.DoesNotExist:
        perk = None

    if not perk:
        perk = Perk.objects.filter(code=code, is_active=True).first()

    # If code has expired or been removed from admin database
    if not perk:
        request.session.pop("offer_applied", None)
        request.session.modified = True
        
        fresh_input_html = render_to_string('store/partials/offer_input.html', {}, request=request)
        fresh_input_wrapper = f'<div id="offer-form-wrapper" hx-swap-oob="true" class="w-full">{fresh_input_html}</div>'
        
        fx_zero = "0" if is_integer else "0.00"
        clear_pricing_oob = f'''
            <span id="summary-discount" hx-swap-oob="true">¥ 0.00</span>
            <span id="discount_amount_foreign" hx-swap-oob="true">{foreign_currency_symbol} ({fx_zero})</span>
        '''
        return clear_pricing_oob + fresh_input_wrapper, fresh_input_wrapper, {"title": "Expired｜已失效", "html": "Sorry, this offer is no longer valid.｜抱歉！此優惠已失效。", "icon": "warning"}
    
    status = PerkEvaluator.get_eligibility_status(
        request.user, perk, session_key=request.session.session_key or "",
    )
    formatted_min_spend = intcomma(f"{perk.safe_min_spending:.2f}")
    offer_input_html = None
    update_offer_error_trigger_data = None

    if status == "REQUIRES_AUTHENTICATION":
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(
            request, 
            "Authentication Required｜請先登入會員", 
            "This promo code is only available for registered members.<br>此優惠碼僅限註冊會員使用，請先登入或註冊以套用優惠。"
        )
    elif status == "VALID" and compute_perk_min_spend_figure(cart, perk) < Decimal(str(perk.safe_min_spending).replace(",", "")):
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(request, "Minimum Spend Not Met\n未達最低消費金額", f"Sorry, this offer requires a minimum spending of CNY { formatted_min_spend }.<br>很抱歉，此優惠需消費滿 { formatted_min_spend } 元方可使用。請再多選購一些商品以符合資格。")
    elif status == "OUT_OF_STOCK":
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(request, "Limit Reached\n優惠名額已滿", "All available offers have been claimed.<br>此優惠名額已滿，感謝您的支持。")
    elif status == "ALREADY_USED":
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(request, "Already Redeemed\n此優惠碼已使用", "This promo code has already been used.<br>您已使用過此優惠碼。")
    elif status == "NO_DOB_DATA":
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(request, "Missing birthday information\n缺少您的生日資訊", "We don’t have your birthday data, so this promo cannot be applied.<br>我們沒有您的生日資料，因此無法套用此優惠。")
    elif status == "FEMALE_ONLY" :
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(request, "Ladies only\n女士專屬限定", "This promo code is only available for female members.<br>此優惠碼僅限女性會員使用。")
    elif status in ("EXPIRED", "THIS_BIRTHDAY_PERK_EXPIRED", "NEW_MEMBER_PERK_EXPIRED", "THIS_ANNIVERSARY_PERK_EXPIRED"):
        offer_input_html, update_offer_error_trigger_data = htmx_invalid_offer_update_response(request, "Offer Expired\n優惠已過期", "Sorry, this offer has expired.<br>抱歉！您輸入的優惠碼已過期。")
    
    # Successful Validated Path
    elif status == "VALID":
        discount_type = perk.discount_type
        discount_rate_or_amount = Decimal(str(perk.discount_value).replace(",", ""))
        cart_base_total = compute_perk_discount_base(cart, perk)
        
        if discount_type == 'percentage':
            discount_amount = cart_base_total * discount_rate_or_amount / Decimal('100')
        elif discount_type == 'fixed_amount':
            discount_amount = min(discount_rate_or_amount, cart_base_total)
        else:
            discount_amount = Decimal('0.00')

        fx_offer = quantize_amount(discount_amount * rate, currency_code)

        request.session["offer_applied"] = {
            "offer_code": code,
            "discount_amount": intcomma(f"{discount_amount:.2f}"),
            "discount_amount_foreign": format_fx_value(fx_offer, currency_code),
            "is_personal_member_code": offer_data.get("is_personal_member_code", False)
        }
        request.session.modified = True

        context = {
            'active_code': code, 
            'perk_code': perk.code, 
            'discount': intcomma(f"{discount_amount:.2f}"),
            'offer_applied_foreign': format_fx_value(fx_offer, currency_code),
            'foreign_currency_symbol': foreign_currency_symbol,
            'is_integer': is_integer,
            'is_oob': True
        }
        
        offer_oob_html = render_to_string('store/partials/offer_active.html', context, request=request)
        pricing_oob = f'''
            <span id="summary-discount" hx-swap-oob="true">¥ ({intcomma(f"{discount_amount:.2f}")})</span>
            <span id="discount_amount_foreign" hx-swap-oob="true">{foreign_currency_symbol} ({format_fx_value(fx_offer, currency_code)})</span>
        '''
        
        # 💡 Return exactly three items cleanly
        return offer_oob_html + pricing_oob, "", None
        
    # Invalid / Ineligible Track
    if offer_input_html is not None and update_offer_error_trigger_data is not None:
        updated_offer_input_oob = f'<div id="offer-form-wrapper" hx-swap-oob="true" class="w-full">{offer_input_html}</div>'
        
        fx_offer_zero = "0" if is_integer else "0.00"
        pricing_resets_oob = f'''
            <span id="summary-discount" hx-swap-oob="true">¥ (0.00)</span>
            <span id="discount_amount_foreign" hx-swap-oob="true">{ foreign_currency_symbol } ({fx_offer_zero})</span>
        '''

        request.session.pop("offer_applied", None)
        request.session.modified = True
        return pricing_resets_oob, updated_offer_input_oob, update_offer_error_trigger_data

    else:
        return "", "", None


def get_cart_summary_oob(request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate):
    """Helper to render the full cart summary table body as an OOB swap."""
    
    # Reconcile session against the live cart before reading. The offer
    # discount is authoritative only after update_offer has re-run against
    # the current cart contents. Without this, a second browser session
    # that didn't mutate the cart renders a stale discount against fresh
    # subtotals (Gotcha 118, multi-tab drift).
    update_offer(request, cart)

    def get_session_fx(key, nested_key):
        return request.session.get(key, {}).get(nested_key, "0")
    
    cny_shipping_str = get_session_fx("shipping_data", "shipping_cost")
    cny_offer_str = get_session_fx("offer_applied", "discount_amount")
    cny_voucher_applied_str = get_session_fx("applied_voucher", "applied_voucher_amount")

    fx_shipping_str = get_session_fx("shipping_data", "shipping_cost_foreign")
    fx_offer_str = get_session_fx("offer_applied", "discount_amount_foreign")
    fx_voucher_applied_str = get_session_fx("applied_voucher", "applied_voucher_amount_foreign")

    def clean_model_fx(val_str):
        return Decimal(str(val_str).replace(",", ""))

    cny_physical = cart.get_physical_products_subtotal()
    cny_electronic = cart.get_e_products_subtotal()
    cny_voucher_p = cart.get_voucher_products_subtotal()

    fx_physical_str = format_fx_value(
        clean_model_fx(cart.get_physical_products_subtotal_foreign(foreign_currency_code, locked_rate)), 
        foreign_currency_code
    )
    fx_electronic_str = format_fx_value(clean_model_fx(cart.get_e_products_subtotal_foreign(foreign_currency_code, locked_rate)), foreign_currency_code)
    fx_voucher_p_str = format_fx_value(clean_model_fx(cart.get_voucher_products_subtotal_foreign(foreign_currency_code, locked_rate)), foreign_currency_code)

    cny_discount_val = clean_decimal(cny_offer_str)
    fx_discount_val = clean_decimal(fx_offer_str)
    cny_voucher_applied_val = clean_decimal(cny_voucher_applied_str)
    fx_voucher_applied_val = clean_decimal(fx_voucher_applied_str)

    cny_discount_display = f"{intcomma(f'{cny_discount_val:.2f}')}" if cny_discount_val > 0 else "0.00"
    fx_discount_display = f"{fx_offer_str}" if fx_discount_val > 0 else f"0{'' if is_integer else '.00'}"
    cny_voucher_display = f"{intcomma(f'{cny_voucher_applied_val:.2f}')}" if cny_voucher_applied_val > 0 else "0.00"
    fx_voucher_display = f"{fx_voucher_applied_str}" if fx_voucher_applied_val > 0 else f"0{'' if is_integer else '.00'}"

    cart_items = CartItem.objects.filter(cart=cart, is_active=True)
    has_physical_items = cart_items.filter(product_variation__product__is_physical=True).exists()
    has_e_items = cart_items.filter(product_variation__product__is_physical=False, product_variation__product__is_voucher=False).exists()
    has_cash_voucher_items = cart_items.filter(product_variation__product__is_voucher=True).exists()

    summary_context = {
        "has_physical_items": has_physical_items,
        "has_e_items": has_e_items,
        "has_cash_voucher_items": has_cash_voucher_items,
        "foreign_currency_symbol": foreign_currency_symbol,
        "foreign_currency_code": foreign_currency_code,
        "physical_products_total": cny_physical,
        "physical_products_total_foreign": fx_physical_str,
        "shipping_cost": cny_shipping_str,
        "shipping_cost_foreign": fx_shipping_str,
        "e_products_total": cny_electronic,
        "e_products_total_foreign": fx_electronic_str,
        "offer_applied": cny_discount_display,
        "offer_applied_foreign": fx_discount_display,
        "voucher_applied": cny_voucher_display,
        "voucher_applied_foreign": fx_voucher_display,
        "voucher_products_total": cny_voucher_p,
        "voucher_products_total_foreign": fx_voucher_p_str,
        "is_oob": True,
    }
    
    # Extract total payable directly from the ledger to ensure it matches
    _, fmt_cny_payable, fmt_fx_payable = update_total_payable(request, cart)
    summary_context["total_payable"] = fmt_cny_payable
    summary_context["total_payable_foreign"] = fmt_fx_payable

    summary_cart_total_html = render_to_string("store/partials/cart_summary.html", summary_context, request)
    tbody_html = f"""
        <table>
            <tbody id="cart_summary_section"
                hx-get="/carts/update_exchange_rate_api/"
                hx-trigger="refresh_forex from:body"
                hx-swap-oob="true"
                hx-swap="none"
            >
                {summary_cart_total_html}
            </tbody>
        </table>
    """
    
    thead_html = render_to_string("store/partials/cart_summary_thead_rows.html", {
        "foreign_currency_code": foreign_currency_code,
        "currency_selection": CURRENCIES,
        "request": request,
    }, request=request)
        
    return tbody_html, thead_html


def update_costs_oobs(request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate):
    """
    Unified Shared Cost Calculation Matrix.
    Enforces a strict Ledger-First execution order while filtering out empty 
    string elements to completely prevent id="undefined" console errors.
    """
    oob_updates = []
    triggers = {}

    # 1. Run dynamic background calculations silently inside session states
    shipping_html, summary_html = update_shipping_cost(request, cart)

    offer_oob_html, updated_offer_input_oob, update_offer_error_trigger_data = update_offer(request, cart)
    
    # Securely append non-empty string payloads to your OOB updates list
    if offer_oob_html and str(offer_oob_html).strip(): 
        oob_updates.append(offer_oob_html)
    if updated_offer_input_oob and str(updated_offer_input_oob).strip(): 
        oob_updates.append(updated_offer_input_oob)
        
    if update_offer_error_trigger_data is not None:
        triggers["errorMssg"] = update_offer_error_trigger_data 

    # Execute Voucher Applied Deductions
    updated_voucher_oob_string = update_applied_voucher(request, cart)
    if updated_voucher_oob_string and str(updated_voucher_oob_string).strip(): 
        oob_updates.append(updated_voucher_oob_string)

    # =============================================================
    # 🔒 2. RUN THE MASTER LEDGER CORE ANCHOR
    # =============================================================

    # Header calculations summary row
    updated_header_summary = update_header_cart_summary(request, cart)
    if updated_header_summary and str(updated_header_summary).strip():
        oob_updates.append(updated_header_summary)

    # Render the cart summary <tbody> AND its <thead> as two OOB fragments.
    # The <thead> must be emitted separately because the inner currency
    # switcher's `{% if foreign_currency_code != 'CNY' %}` collapse lives
    # there — swapping only the <tbody> leaves the header columns stuck on
    # the previous layout.
    tbody_html, thead_rows_html = get_cart_summary_oob(
        request, cart, is_integer, foreign_currency_code, foreign_currency_symbol, locked_rate
    )
    if tbody_html:
        oob_updates.append(tbody_html)
    if thead_rows_html:
        oob_updates.append(
            f'<table><thead id="cart_summary_thead" hx-swap-oob="true" '
            f'class="font-normal select-none border-b border-base-100">{thead_rows_html}</thead></table>'
        )

    if shipping_html:
        styled_shipping_oob = shipping_html.replace(
            'id="shipping-cost-display"', 
            'id="shipping-cost-display" hx-swap-oob="true"'
        )
        oob_updates.append(styled_shipping_oob)
    
    return oob_updates, triggers


def update_header_cart_list(request, updated_cart_items):
    context = {
        "current_cart_items": updated_cart_items
    }
    return render_to_string('store/partials/header_cart_list.html', context, request=request)


def update_cart_totals(request, updated_cart_items, cart):
    """
    Surgically pushes category subtotal fragments to the client.
    Reads directly from your locked component entries to enforce absolute balance.
    """
    if not cart or cart.get_items_count() == 0:
        return ""
        
    is_integer, currency_code = get_currency_format(request)
    symbol = CURRENCY_SYMBOL.get(currency_code, '$')
    rate = _get_rate_for_request(request, currency_code)

    cny_physical = Decimal(str(cart.get_physical_products_subtotal() or 0).replace(",", ""))
    cny_electronic = Decimal(str(cart.get_e_products_subtotal() or 0).replace(",", ""))
    cny_voucher_p = Decimal(str(cart.get_voucher_products_subtotal() or 0).replace(",", ""))
    
    # Side-effect call: refresh session['shipping_data'] and the offer/voucher
    # foreign twins so the checkout view's CheckoutInfo write stays coherent.
    # The three fx_* values below are computed from the model, not from these.
    _, _, _ = update_total_payable(request, cart)

    fx_physical = quantize_amount(cny_physical * rate, currency_code)
    fx_electronic = quantize_amount(cny_electronic * rate, currency_code)
    fx_voucher_p = quantize_amount(cny_voucher_p * rate, currency_code)

    cart_totals_html = []
    cart_totals_html.append(get_row_oob("physical_items_row", "Physical Products", "實物商品", "physical_products_total", "physical_products_total_foreign", intcomma(f"{cny_physical:.2f}"), format_fx_value(fx_physical, currency_code), symbol, is_integer))
    cart_totals_html.append(get_row_oob("e_items_row", "eProducts", "電子商品小計", "e_products_total", "e_products_total_foreign", intcomma(f"{cny_electronic:.2f}"), format_fx_value(fx_electronic, currency_code), symbol, is_integer))
    cart_totals_html.append(get_row_oob("voucher_items_row", "Voucher Purchase", "禮品券購買金額", "voucher_purchase_total", "voucher_purchase_total_foreign", intcomma(f"{cny_voucher_p:.2f}"), format_fx_value(fx_voucher_p, currency_code), symbol, is_integer))
    return "".join(filter(None, cart_totals_html))


def get_cart_totals(request, cart):
    is_integer, foreign_currency_code = get_currency_format(request)
    foreign_currency_symbol = CURRENCY_SYMBOL[foreign_currency_code]
    locked_rate = get_or_lock_checkout_rate(request, foreign_currency_code)
    
    cart_grand_total = cart.get_cart_total()
    cart_total_foreign = cart.get_cart_total_foreign(foreign_currency_code, locked_rate)

    physical_products_total = cart.get_physical_products_subtotal()
    physical_products_total_foreign = cart.get_physical_products_subtotal_foreign(foreign_currency_code, locked_rate)

    e_products_total = cart.get_e_products_subtotal()
    e_products_total_foreign = cart.get_e_products_subtotal_foreign(foreign_currency_code, locked_rate)

    voucher_products_total = cart.get_voucher_products_subtotal()
    voucher_products_total_foreign = cart.get_voucher_products_subtotal_foreign(foreign_currency_code, locked_rate)

    cart_items_quantity = cart.get_items_count()
    return cart_grand_total, cart_total_foreign, physical_products_total, physical_products_total_foreign, \
        e_products_total, e_products_total_foreign, voucher_products_total, voucher_products_total_foreign, \
        foreign_currency_symbol, cart_items_quantity


def validate_email_mx_domain(email_string):
    """
    Verifies that the target email's domain actually has active 
    routing records to catch dead domains or typos before payment processes.
    """
    if not email_string or "@" not in email_string:
        return
        
    try:
        # Extract the domain string parameter cleanly
        _, domain = email_string.split('@', 1)
        domain = domain.strip()
        
        # Perform a fast native low-level DNS lookup check for the domain's server records
        # This will fail quickly if the domain is completely fictional (e.g., "gamil.con")
        socket.gethostbyname(domain)
        
    except (socket.gaierror, ValueError):
        # Raise an explicit validation error caught cleanly by your Django form loop layout
        raise ValidationError(
            "The email domain appears to be invalid or unavailable. Please check your spelling.｜電子郵件網域無效，請檢查拼字。"
        )


# def checkout_apply_voucher(request, user_input): # save for later use
#     try:
#         with transaction.atomic():
#             # 1. Lock the user's voucher row so no other tab can read the balance yet
#             vouchers = (
#                 CustomerVoucher.objects
#                 .filter(owner=request.user, is_used=False, balance__gt=0)
#                 .select_for_update()
#                 .order_by('created_date')
#             )
#             remaining_to_deduct = user_input

#             for voucher in vouchers:
#                 if remaining_to_deduct <= 0:
#                     break

#                 # Determine how much to take from THIS specific voucher
#                 deduction = min(voucher.balance, remaining_to_deduct)

#                 # Update voucher balance
#                 voucher.balance = F('balance') - deduction
#                 voucher.save()

#                 # Refresh to check if it's now empty
#                 voucher.refresh_from_db()
#                 if voucher.balance <= 0:
#                     voucher.is_used = True
#                     voucher.used_date = timezone.now()
#                     voucher.save()

#                 remaining_to_deduct -= deduction

#             # Final safety check
#             if remaining_to_deduct > 0:
#                 # This should technically not happen due to initial total_avilable check
#                 raise ValueError("Balance mismatch during processing.")
#     except Exception as e:
#         return htmx_invalid_offer_response(request, "Input Error\輸入錯誤", f"An error occurred while applying your balance.<br>禮品券適用過程中有錯誤。")
