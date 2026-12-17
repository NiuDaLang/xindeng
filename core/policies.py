# core/policies.py
"""
Named policy constants.

Each of these was previously a literal at its call site. Extracting them
here means a policy change is one edit, not a grep. The values are
unchanged from the literals they replace; the extraction is pure.

See the 2026-11-06 handoff section "policy constants" for the
reasoning on each window.

Perk locks (UserPerk) are TTL-based — a stale perk lock is a UX
inconvenience, not a fund-safety hazard, because the perk row is
cheap to re-acquire.

Voucher locks (CustomerVoucher) are EVENT-based, not TTL-based. A
voucher row stays locked until the order is paid (where the balance
is debited and the lock cleared) or the bank hold expires at 72h
(where check_and_expire_hold restores the balance and clears the
lock). There is no VOUCHER_LOCK_MINUTES constant anymore. See
carts.utils._lock_vouchers_for_session and the 2026-12-07 design.
"""

from decimal import Decimal

# Session-pinned display-rate validity. Every page that shows a foreign
# equivalent pins a rate once on load (via carts.utils.get_or_lock_checkout_rate)
# and treats it as authoritative for this many hours. Beyond that, the
# next page load re-pins.
RATE_LOCK_HOURS = 24

# Offline bank-transfer hold window. Set in orders.views.place_order as
# inventory_hold_expiry; the check_and_expire_hold task fires at this
# offset.
BANK_HOLD_HOURS = 72

# Voucher-lock abandonment window. If a session holds a
# CustomerVoucher lock and has not touched the cart in this many
# minutes, another session's apply attempt will silently recover the
# lock (release the previous holder's locks and apply its own
# amount). Replaces the old force_takeover_voucher + confirm-SWAL
# flow. See carts.views.apply_voucher and the 2026-12-12 design
# discussion.
ABANDONED_LOCK_MINUTES = 15

# Instant e-product download token lifetime. Issued by
# orders.utils.issue_download_token with the default ttl_hours.
DOWNLOAD_TOKEN_INSTANT_HOURS = 168  # 7 days

# CUSTOM (made-to-order) digital delivery token lifetime. Longer than
# the instant window because the customer has waited weeks for the work;
# see store.views.review_vault_upload_approve.
DOWNLOAD_TOKEN_CUSTOM_HOURS = 8760  # 365 days

# Customer self-service cancellation window for instant e-products.
# After this many days from order creation, the online cancellation gate
# (Order.evaluate_cancellation_details) refuses.
EPRODUCT_CANCEL_WINDOW_DAYS = 7

# Row-lock window for UserPerk rows held by an active checkout session.
# Same shape as VOUCHER_LOCK_MINUTES, different resource. Both are
# written and released together in the same checkout transaction, but
# they govern independent tables and must stay independently tunable.
# (Perk locks still use a short TTL — they are cheap to re-acquire and
# a stale perk lock is not a fund-safety hazard. Voucher locks are
# event-based, not TTL-based; see carts.utils._lock_vouchers_for_session.)
PERK_LOCK_MINUTES = 15

# Default min-spend basis for a new Perk created via the admin form.
# The authoritative value is Perk.min_spend_basis on the row — this
# constant only supplies the initial value when a fresh Perk instance
# is created without explicitly setting one. Do not read this at
# runtime for a stored perk; read the field. See P-9a in
# CONSOLIDATION_HANDOFF_2026-11-30.md.
#
# Values mirror Perk.MinSpendBasis: 'PARTICIPATING' or 'CART_TOTAL'.
# Kept as a plain string rather than importing the model enum to avoid
# core/policies.py depending on accounts.models.
PERK_DEFAULT_MIN_SPEND_BASIS = 'PARTICIPATING'


# Birthday perk window. Two-sided, [birthday - DAYS, birthday + DAYS].
# Named separately from PERK_ANNIVERSARY_WINDOW_DAYS on purpose: the two
# happen to share a value today, but a policy change to one (e.g. giving
# mail-only anniversary perks a longer grace period) should not silently
# change the birthday window. 
BIRTHDAY_WINDOW_DAYS = 7

# Mail-only anniversary perk window. Same two-sided semantics as the
# birthday window, but keyed off the customer's signup anniversary
# rather than their date of birth.
PERK_ANNIVERSARY_WINDOW_DAYS = 7

# Cancellation / refund policy constants (displayed on the
# after_sales_service page and enforced in
# orders.views.process_order_cancellation). Keep in sync:
# the policy page and the cancellation view both read these.
#
# 5% administrative fee on the cash/gateway segment of a refund.
# Applied AFTER the per-line cancellation_fee_pct (from
# Order.evaluate_cancellation_details). Voucher refunds skip this
# fee (vouchers are returned at full net value).
CANCELLATION_ADMIN_FEE_RATE = Decimal('0.05')
CANCELLATION_ADMIN_FEE_PCT = 5   # display integer for template

# The default per-variation cancellation_fee_pct is 0.00; the
# actual per-line fee comes from ProductVariation.cancellation_fee_pct.
# If a global default is wanted, put it here; currently the model
# default is Decimal('0.00').