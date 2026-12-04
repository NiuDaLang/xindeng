# core/policies.py
"""
Named policy constants.

Each of these was previously a literal at its call site. Extracting them
here means a policy change is one edit, not a grep. The values are
unchanged from the literals they replace; the extraction is pure.

See the 2026-11-06 handoff section "policy constants" for the
reasoning on each window.

Voucher and perk locks are named separately on purpose. They happen to
share a 15-minute value today, but they govern different resources
(CustomerVoucher rows vs UserPerk rows), are written by different views,
and a future policy change to one should not silently change the other.
Naming them the same constant would invite exactly that drift.
"""

# Session-pinned display-rate validity. Every page that shows a foreign
# equivalent pins a rate once on load (via carts.utils.get_or_lock_checkout_rate)
# and treats it as authoritative for this many hours. Beyond that, the
# next page load re-pins.
RATE_LOCK_HOURS = 24

# Offline bank-transfer hold window. Set in orders.views.place_order as
# inventory_hold_expiry; the check_and_expire_hold task fires at this
# offset.
BANK_HOLD_HOURS = 72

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

# Row-lock window for CustomerVoucher rows held by an active checkout
# session. Set in carts.views.checkout (lock acquisition) and
# carts.views.cart (stale-lock self-healing release). Stale locks past
# this window are reclaimable by another session.
VOUCHER_LOCK_MINUTES = 15

# Row-lock window for UserPerk rows held by an active checkout session.
# Same shape as VOUCHER_LOCK_MINUTES, different resource. Both are
# written and released together in the same checkout transaction, but
# they govern independent tables and must stay independently tunable.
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
# change the birthday window. Same reasoning as VOUCHER_LOCK_MINUTES
# vs PERK_LOCK_MINUTES.
BIRTHDAY_WINDOW_DAYS = 7

# Mail-only anniversary perk window. Same two-sided semantics as the
# birthday window, but keyed off the customer's signup anniversary
# rather than their date of birth.
PERK_ANNIVERSARY_WINDOW_DAYS = 7