# orders/models.py
from django.db import models
from accounts.models import Account
from accounts.data import DESTINATIONS_FOR_INPUT
from core.policies import EPRODUCT_CANCEL_WINDOW_DAYS
from django.core.validators import MinValueValidator
from store.models import ProductVariation, Product
from carts.models import ProformaInvoice
from accounts.models import CustomerVoucher
from django.conf import settings
from django.dispatch import receiver
from django.db.models.signals import post_save
from django.db.models import Sum
import decimal
from decimal import Decimal
from django.utils import timezone
import uuid


# Create your models here.
class Payment(models.Model):
    PAYMENT_METHODS = (
        ('PayPal', 'PayPal'),
        ('Stripe', 'Stripe'),
        ('AliPay', 'AliPay'),
        ('WeChat', 'WeChat'),
        ('Cash On Delivery', 'Cash On Delivery'),
        ('Credit Card', 'Credit Card'),
        ('Bank Transfer', 'Bank Transfer'),
        ('Mobile Payment', 'Mobile Payment'),
        ('Other', 'Other'),
    )
    PAYMENT_STATUS = (
        ('Pending', 'Pending'),
        ('Completed', 'Completed'),
        ('Failed', 'Failed'),
        ('Cancelled', 'Cancelled'),
        ('Refunded', 'Refunded'),
    )
    
    user            = models.ForeignKey(Account, on_delete=models.CASCADE, blank=True, null=True)
    invoice         = models.ForeignKey(ProformaInvoice, on_delete=models.CASCADE, blank=True, null=True)
    order_id        = models.CharField(max_length=100, blank=True, null=True)
    payment_id      = models.CharField(max_length=100)
    payer_id        = models.CharField(max_length=100, blank=True, null=True)
    payment_method  = models.CharField(max_length=100, choices=PAYMENT_METHODS, default="", blank=False)
    amount_paid     = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.00)
    currency        = models.CharField(max_length=3, default="CNY")
    exchange_rate   = models.DecimalField(max_digits=10, decimal_places=4, default=1.0000)
    cny_equivalent  = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    status          = models.CharField(max_length=100, choices=PAYMENT_STATUS, default="", blank=False)
    created_at      = models.DateTimeField(auto_now_add=True)
    updated_at      = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.payment_id
    
    def get_payment_method(self):
        if self.payment_method == "paypal":
            return "PayPal"
        elif self.payment_method == "stripe":
            return "Stripe"
        elif self.payment_method == "alipay":
            return "AliPay"
        elif self.payment_method == "wechat":
            return "WeChat"
        elif self.payment_method == "cash on delivery":
            return "Cash on Delivery"
        elif self.payment_method == "credit card":
            return "Credit Card"
        elif self.payment_method == "bank transfer":
            return "Bank Transfer"
        elif self.payment_method == "mobile payment":
            return "Mobile Payment"
        elif self.payment_method == "other":
            return "Other"
        else:
            return "Unknown"


class Order(models.Model):
    ORDER_STATUS_CHOICES = [
        ('Hold_Pending', 'Wait Pending｜待付款'),
        ('Processing', 'Processing｜處理中'),
        ('Partly_Dispatched', 'Partly Dispatched｜部分發貨'),
        ('All_Dispatched', 'All Dispatched｜已全部發貨'),
        ('Delivered', 'Delivered｜已妥投完成'),
        ('Cancelled', 'Cancelled｜已取消'),
        ('Refunding', 'Refunding｜退款處理中'),
        ('Refunded', 'Refunded｜已完成退款'),
    ]
    
    user                    = models.ForeignKey(Account, on_delete=models.SET_NULL, blank=True, null=True)
    payment                 = models.ForeignKey(Payment, on_delete=models.SET_NULL, blank=True, null=True)
    order_number            = models.CharField(max_length=50, unique=True)

    # Buyer Context line (Used directly for your auto-generated email loops!)
    email                   = models.EmailField(max_length=100, blank=True, null=True)

    # RECIPIENT'S Physical Package Delivery Details (Renamed)
    recipient_first_name    = models.CharField(max_length=50, blank=True, null=True)
    recipient_last_name     = models.CharField(max_length=50, blank=True, null=True)
    recipient_mobile_area   = models.CharField(blank=True, null=True, max_length=15)
    recipient_mobile_number = models.CharField(blank=True, null=True, max_length=40)

    # E-VOUCHER RECIPIENT's Details
    recipient_email         = models.EmailField(max_length=100, blank=True, null=True)
    gift_message            = models.TextField(max_length=500, blank=True, null=True)

    # Physical delivery destination metrics
    address_line_1          = models.CharField(max_length=255, blank=True, null=True)
    address_line_2          = models.CharField(max_length=255, blank=True, null=True)
    city                    = models.CharField(max_length=100, blank=True, null=True)
    state_province_region   = models.CharField(max_length=100, blank=True, null=True)
    country                 = models.CharField(max_length=2, choices=DESTINATIONS_FOR_INPUT, default="", blank=False)
    postal_code             = models.CharField(max_length=20, blank=True, null=True)
    delivery_note           = models.TextField(blank=True, null=True)
    do_not_send_invoice     = models.BooleanField(default=False)

    # Generic field to hold Taiwan ID, Korea PCCC, etc.
    destination_tax_id      = models.CharField(max_length=50, blank=True, null=True)

    # offer discount info
    offer_code              = models.CharField(max_length=100, blank=True, default="")

    # Financial Totals (Base CNY)
    product_total           = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    shipping_cost           = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    discount                = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    tax                     = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    duty_amount             = models.DecimalField(max_digits=10, decimal_places=2, default=0.0)
    voucher_applied         = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    total_due               = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)

    # Financial Totals (Foreign Currency)
    product_total_foreign   = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    shipping_cost_foreign   = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    discount_foreign        = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    tax_foreign             = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    duty_amount_foreign     = models.DecimalField(max_digits=12, decimal_places=2, default=0.0)
    voucher_applied_foreign = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    total_due_foreign       = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    
    locked_exchange_rate    = models.DecimalField(max_digits=10, decimal_places=4, default=1.0)
    currency_code           = models.CharField(max_length=10, default="HKD")

    # Control Metadata Flags
    ip                      = models.CharField(blank=True, max_length=20)
    is_ordered              = models.BooleanField(default=False)
    is_dispatched           = models.BooleanField(default=False)
    ordered_at              = models.DateTimeField(blank=True, null=True)
    inventory_hold_expiry   = models.DateTimeField(blank=True, null=True)
    order_status            = models.CharField(max_length=100, choices=ORDER_STATUS_CHOICES, default="Hold_Pending", blank=False)
    email_sent              = models.BooleanField(default=False) # 🏦 Tracks bank hold instruction dispatches
    payment_email_sent      = models.BooleanField(default=False) # Tracks absolute paid confirmation receipts separately

    # 🌟 NEW CANCELLATION LEDGER SNAPSHOT FIELDS
    refund_type             = models.CharField(max_length=20, blank=True, null=True, help_text="VOUCHER or CASH")
    user_classification     = models.CharField(max_length=20, blank=True, null=True, help_text="MEMBER or GUEST")
    is_online_gateway       = models.BooleanField(default=True, help_text="True for PayPal/Stripe, False for Bank Wires")
    
    # Financial metrics recorded in base currency (CNY) and payment currency natively
    total_cancellation_fee_applied  = models.DecimalField(max_digits=10, decimal_places=2, default=decimal.Decimal('0.00'))
    restored_voucher_pool_amount    = models.DecimalField(max_digits=10, decimal_places=2, default=decimal.Decimal('0.00'))
    net_cash_payout_amount_foreign  = models.DecimalField(max_digits=12, decimal_places=2, default=decimal.Decimal('0.00'))
    
    # Store the string UUID pointer to any newly generated CustomerVoucher row
    refund_voucher_id_str           = models.CharField(max_length=100, blank=True, null=True)
    is_self_service_cancelled       = models.BooleanField(default=False, help_text="True if done via customer web portal, False if staff-managed")

    created_at              = models.DateTimeField(auto_now_add=True)
    updated_at              = models.DateTimeField(auto_now=True)

    # Set only upon true payment clearance
    def __str__(self):
        return self.order_number

    
    def update_fulfillment_status(self):
        """
        🌟 CHRONO LOGIC ORDER STATUS ENGINE
        Analyzes item categories and fulfillment lines to automatically 
        apply granular order statuses across split shipments matching ORDER_STATUS_CHOICES.
        """
        if not self.is_ordered and self.order_status == 'Hold_Pending':
            return

        # Terminal statuses are never overwritten by this engine.
        # Cancelled and Refunded are set by the cancellation pipeline
        # (or by staff via admin) and must not be silently downgraded to
        # Processing by a subsequent recalculation — e.g. a signal fired
        # by OrderProduct.save() after a staff edit to a line on a
        # cancelled order. See core/tests/test_cancellation_eligibility.py
        # for the tests that caught this.
        if self.order_status in ('Cancelled', 'Refunded'):
            return

        lines = self.items.all()
        if not lines.exists():
            return

        # 1. Check status groupings across your product catalogue variations
        total_items = lines.count()
        physical_lines = lines.filter(product_variation__product__is_physical=True)
        voucher_lines = lines.filter(product_variation__product__is_voucher=True)
        instant_digital_lines = lines.filter(
            product_variation__product__is_digital=True, 
            product_variation__product__digital_fulfillment_type='INSTANT'
        )
        custom_digital_lines = lines.filter(
            product_variation__product__is_digital=True, 
            product_variation__product__digital_fulfillment_type='CUSTOM'
        )

        # 2. Count lines actively cleared by shipment passes or admin actions
        dispatched_physical_count = physical_lines.filter(is_dispatched=True).count()
        dispatched_custom_digital_count = custom_digital_lines.filter(is_dispatched=True).count()

        # 3. Vouchers and Instant Digitals are auto-fulfilled instantly upon successful checkout payment
        auto_fulfilled_count = voucher_lines.count() + instant_digital_lines.count()
        total_fulfilled_lines = dispatched_physical_count + dispatched_custom_digital_count + auto_fulfilled_count

        # 4. State Router Logic Gate Mapping Matrix
        if total_fulfilled_lines == 0:
            self.order_status = 'Processing'
        elif total_fulfilled_lines < total_items:
            self.order_status = 'Partly_Dispatched'
        elif total_fulfilled_lines == total_items:
            # If there are physical lines, it shifts to All_Dispatched (waiting for delivery).
            # If it contains digital goods or self-vouchers only, it moves instantly to Delivered!
            if physical_lines.exists():
                self.order_status = 'All_Dispatched'
            else:
                self.order_status = 'Delivered'

        # Note: We do not call self.save() here since your views and signals 
        # handle committing the fields via update_fields=['order_status'] atomically!

    def get_total_items_count(self):
        """
        Calculates the true aggregate sum of all item quantities purchased.
        """
        result = self.items.aggregate(total_qty=Sum('quantity'))
        return result['total_qty'] or 0

    def evaluate_cancellation_details(self):
        """
        Deep Validation Engine for Python Views.
        Returns a tuple: (is_eligible: bool, total_fee: Decimal, message: str)
        """
        # Hard block: If the order has already been cancelled or refunded, exit early
        if self.order_status in ['Cancelled', 'Refunded']:
            return False, decimal.Decimal('0.00'), "Order already cancelled. / 訂單先前已取消。"

        now = timezone.now()
        aggregate_fee = decimal.Decimal('0.00')
        order_items = self.items.all()

        if not order_items.exists():
            return False, decimal.Decimal('0.00'), "Order contains no items. / 訂單內無商品。"

        # Hard block: If the order has an applied Discount
        if self.discount > 0:
            return False, decimal.Decimal('0.00'), "Orders with promotional offers applied require manual processing. Please contact support. / 包含特惠折抵的訂單無法線上自動取消，請洽客服人員。"

        for item in order_items:
            product = item.product
            product_variation = item.product_variation
            
            # 🌟 STEP A: Physical item dispatch verification guard
            if product.is_physical and item.is_dispatched:
                return False, decimal.Decimal('0.00'), f"Physical item '{product.product_name} {product_variation.get_sku()}' has been dispatched. / 實體商品已發貨，不可取消。"

            # 🌟 STEP A.5: Custom digital — made to order, admin-mediated
            # cancellation only.
            #
            # Dispatch order after this change, and why:
            #
            #   discount > 0                 → manual processing message
            #   physical + dispatched        → dispatched message
            #   CUSTOM digital               → "contact support" message (NEW)
            #   INSTANT + claimed            → claimed message
            #   INSTANT + window expired     → window expired message
            #   voucher + partially used     → voucher claimed message
            #   none of the above            → eligible
            #
            # The CUSTOM branch sits between the physical and INSTANT
            # branches because that is where "this line needs admin
            # mediation" logically sits: physically dispatched lines
            # are past the point of customer action (the parcel is in
            # transit), CUSTOM lines are past the point of self-service
            # action (the artisan may have begun work), and INSTANT
            # lines are past the point of self-service action only
            # when the customer has downloaded or the window has
            # closed.
            #
            # The discount > 0 early return (above the loop) fires
            # before this branch. That is correct: a discounted CUSTOM
            # order sees the discount message, which is also a
            # "contact support" instruction. The customer's next step
            # is identical either way.
            #
            # This branch is unconditional at every order stage. The
            # CUSTOM policy is not stage-dependent: made-to-order never
            # becomes self-service-cancellable, not after approval, not
            # after download. Do not add stage-specific carve-outs here
            # without re-opening the policy decision.
            elif product.is_digital and product.digital_fulfillment_type == 'CUSTOM':
                return False, decimal.Decimal('0.00'), (
                    f"Custom digital item '{product.product_name} "
                    f"{product_variation.get_sku()}' is made-to-order and "
                    f"cannot be cancelled online. Please contact support. "
                    f"/ 客製數位作品需線下洽詢客服辦理取消。"
                )
            
            # 🌟 STEP B: Instant digital download claiming & time window boundaries
            elif product.is_digital and product.digital_fulfillment_type == 'INSTANT' and not product.is_voucher:
                if item.is_claimed:
                    return False, decimal.Decimal('0.00'), f"Digital item '{product.product_name} {product_variation.get_sku()}' has already been claimed. / 數位產品已下載領取，無法取消。"
                if (now - self.created_at).days > EPRODUCT_CANCEL_WINDOW_DAYS:
                    return False, decimal.Decimal('0.00'), "The 7-day digital download window has expired. / 已超過 7 天數位產品鑑賞期限制。"

            # 🌟 STEP C: Unused voucher item validation traces
            elif product.is_voucher and item.is_partially_used:
                return False, decimal.Decimal('0.00'), "Gift credit voucher has been partially consumed or claimed. / 禮品券已被核銷使用，無法取消。"

            item_fee = item.product_price * item.quantity * (product_variation.cancellation_fee_pct / decimal.Decimal('100.00'))
            aggregate_fee += item_fee

        return True, aggregate_fee, "Eligible / 可線上自動取消訂單"

    @property
    def can_be_cancelled_online(self):
        """
        🌟 CLEAN WORKAROUND FOR DJANGO TEMPLATES
        Extracts only the boolean value from the detailed validation helper.
        Usage in HTML: {% if order.can_be_cancelled_online %}
        """
        is_eligible, _, _ = self.evaluate_cancellation_details()
        return is_eligible

    @property
    def estimated_cancellation_fee(self):
        """
        🌟 OPTIONAL BONUS PROPERTY FOR TEMPLATES
        Allows you to display the cancellation fee in your markup easily if needed.
        Usage in HTML: {{ order.estimated_cancellation_fee }}
        """
        _, total_fee, _ = self.evaluate_cancellation_details()
        return total_fee

    @property
    def has_physical_items(self):
        """
        Evaluates whether this order contains any physical warehouse items.
        """
        return self.items.filter(product_variation__product__is_physical=True).exists()

    @property
    def delivery_mode(self):
        """
        The customer-facing delivery mode for this order, as a single
        string. Used by the ledger's "Delivery Type" badge and by the
        order-complete receipt copy.

        Values: "physical", "custom", "instant", "voucher".

        Precedence: physical > custom > instant > voucher. See the
        docstring on the ledger template for why custom beats instant
        (a mixed CUSTOM+INSTANT order still has a CUSTOM line in
        flight; "auto-fulfilled" would be a lie for the CUSTOM part).

        Empty orders return "instant" — a fail-safe, since empty
        orders should not exist but the ledger must render something.
        """
        items = self.items.all()
        if items.filter(product__is_physical=True).exists():
            return "physical"
        if items.filter(
            product__is_digital=True,
            product__digital_fulfillment_type="CUSTOM",
        ).exists():
            return "custom"
        if items.filter(
            product__is_digital=True,
            product__digital_fulfillment_type="INSTANT",
        ).exists():
            return "instant"
        if items.filter(product__is_voucher=True).exists():
            return "voucher"
        return "instant"
    
    @property
    def visible_tracking_records(self):
        """
        Dynamic Visibility Logic Matrix mapping your specific order statuses.
        Returns a filtered queryset of tracking records or None.
        """
        # 1. Guard check: If there are no physical goods, tracking is irrelevant
        if not self.has_physical_items:
            return None

        # 2. Strict whitelist configuration: Only display tracking for active transit statuses
        tracking_allowed_statuses = ['Partly_Dispatched', 'All_Dispatched', 'Delivered']
        if self.order_status not in tracking_allowed_statuses:
            return None

        # 3. Handle Partly_Dispatched split-shipment states
        if self.order_status == 'Partly_Dispatched':
            # Only display tracking records linked to lines that have been marked as dispatched
            return self.tracking_records.filter(order_product__is_dispatched=True)

        # 4. Handle fully completed states ('All_Dispatched', 'Delivered')
        # Return all tracking numbers assigned to this order
        return self.tracking_records.all()

    @property
    def is_cancellable_via_ui(self):
        """
        Whether the customer-facing Cancel button should be shown and
        process_order_cancellation will accept the request.

        Hold_Pending (unpaid) orders are ALWAYS cancellable via UI — they
        have no settlement to unwind, so the discount > 0 gate in
        evaluate_cancellation_details (which exists for paid orders) does
        not apply. Paid orders are cancellable only when
        can_be_cancelled_online is True.

        Mirrors the _is_unpaid_hold gate in process_order_cancellation.
        If that gate changes, change this too, or the button and the view
        will disagree.
        """
        if self.order_status == 'Hold_Pending' and not self.is_ordered:
            return True
        return self.can_be_cancelled_online


class OrderProduct(models.Model):
    order                   = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    payment                 = models.ForeignKey(Payment, on_delete=models.SET_NULL, blank=True, null=True)
    user                    = models.ForeignKey(Account, on_delete=models.CASCADE, blank=True, null=True)
    product                 = models.ForeignKey(Product, on_delete=models.PROTECT)
    product_variation       = models.ForeignKey(ProductVariation, on_delete=models.CASCADE, blank=True, null=True)
    product_price           = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    quantity                = models.IntegerField(default=1)
    ordered                 = models.BooleanField(default=False)
    is_dispatched           = models.BooleanField(default=False)

    fulfilled_by            = models.ForeignKey(
                                'creators.CreatorProfile',
                                on_delete=models.SET_NULL,
                                null=True, blank=True,
                                related_name='fulfilled_lines',
                              )
    fulfillment_started_at  = models.DateTimeField(null=True, blank=True)
    dispatched_at           = models.DateTimeField(null=True, blank=True)
    digital_file_path       = models.CharField(max_length=255, blank=True, null=True)

    # E-Product Specific Claim Safety Trackers
    is_claimed              = models.BooleanField(default=False)
    claim_timestamp         = models.DateTimeField(null=True, blank=True)

    # Set when the parent Order is paid (Order.is_ordered flips True).
    # Used by the stock-badge helper to distinguish sold units from
    # in-flight carts. Backfilled for existing ordered lines by the
    # data migration below.
    sold_at                 = models.DateTimeField(
                                null=True, blank=True, db_index=True,
                                help_text=(
                                    "Set when this line's parent Order is paid "
                                    "(is_ordered=True). Null on unpaid holds and "
                                    "on lines created before this field existed "
                                    "until backfilled."
                                ),
                              )

    # Voucher Product Specific Usage Control Vectors
    issued_voucher_uuid     = models.UUIDField(null=True, blank=True)
    is_partially_used       = models.BooleanField(default=False)
    
    created_at              = models.DateTimeField(auto_now_add=True)
    updated_at              = models.DateTimeField(auto_now=True)

    # ── Commission snapshot (Invariant 1) ──
    platform_commission_pct = models.DecimalField(
        max_digits=5, decimal_places=2,
        default=Decimal('0.00'),
        help_text="Snapshot of ProductVariation.platform_commission_pct at order-creation time.",
    )
    platform_commission_amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        help_text="Computed: product_price × quantity × platform_commission_pct / 100.",
    )

    # ── Discount attribution (Invariant 2) ──
    discount_absorbed_by_artisan_cny = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(0)],
        help_text=(
            "CNY portion of this line's discount that the artisan absorbs. "
            "Reduces the artisan's settlement."
        ),
    )
    discount_absorbed_by_platform_cny = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(0)],
        help_text=(
            "CNY portion of this line's discount that the platform absorbs. "
            "GUARDED: cannot exceed platform_commission_amount. Platform "
            "cannot go net-negative on this line."
        ),
    )
    applied_perk_code = models.CharField(max_length=100, blank=True, default="")

    # ── Dispatch mode (Invariant 3) ──
    class DispatchMode(models.TextChoices):
        DIRECT_TO_CUSTOMER = 'DIRECT', 'Direct to customer'
        VIA_PLATFORM_HUB  = 'VIA_HUB', 'Via platform hub (China)'
        UNDECIDED         = 'UNDECIDED', 'Not yet chosen'

    dispatch_mode = models.CharField(
        max_length=10,
        choices=DispatchMode.choices,
        default=DispatchMode.UNDECIDED,
        help_text=(
            "Chosen by the artisan when marking the line dispatched. "
            "Undecided on lines that have not yet been dispatched."
        ),
    )
    dispatch_mode_chosen_at = models.DateTimeField(null=True, blank=True)

    # ── Shipping economics (Invariant 4 — inert in Session A, populated in Backlog 39) ──
    shipping_charged_to_customer_cny = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        help_text=(
            "This line's allocated share of Order.shipping_cost. "
            "Populated in Backlog 39; zero in Session A."
        ),
    )
    actual_shipping_cost_cny = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        help_text=(
            "The ACTUAL international shipping cost the artisan bore "
            "(DIRECT mode) or the platform bore (VIA_HUB mode), in CNY. "
            "Populated in Backlog 39."
        ),
    )
    shipping_shortfall_absorbed_by_artisan_cny = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(0)],
        help_text=(
            "For DIRECT mode: max(0, actual_shipping_cost_cny - "
            "shipping_charged_to_customer_cny). Reduces artisan settlement. "
            "Populated in Backlog 39."
        ),
    )
    shipping_surplus_returned_to_artisan_cny = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(0)],
        help_text=(
            "For DIRECT mode: max(0, shipping_charged_to_customer_cny - "
            "actual_shipping_cost_cny). Added to artisan settlement. "
            "Populated in Backlog 39."
        ),
    )

    def __str__(self):
        return str(self.product_variation)
    
    def get_subtotal(self):
        return self.product_price * self.quantity

    @property
    def pending_vault_upload_count(self):
        """
        Number of ArtisanVaultUpload rows for this specific order-product
        line that are currently PENDING review.

        This is the per-line sibling of ProductVariation.pending_vault_upload_count
        and Product.pending_vault_upload_count. The three serve different
        audiences and must not be collapsed:

          * Product.pending_vault_upload_count — the products-list page
            and edit-page header: "how much work is waiting on this
            product?"
          * ProductVariation.pending_vault_upload_count — the variation
            card on the product-edit page: "which specific variation is
            blocked?"
          * OrderProduct.pending_vault_upload_count — the pending-custom-
            digital card on the artisan orders dashboard: "does this
            order line already have a file awaiting admin review?"

        The distinction between the variation-level and order-product-
        level counts is load-bearing for CUSTOM delivery: a single
        variation can have multiple CUSTOM order lines, and each line's
        upload is scoped to its order_product (see the second partial
        unique constraint on ArtisanVaultUpload, unique_pending_upload_
        per_order_product). The variation-level count aggregates across
        those lines; the order-product-level count is per-line. Reading
        the wrong one in the orders dashboard would show a badge on
        every line the moment any line on that variation had a pending
        upload.

        The partial unique constraint caps this at 1 in practice, but
        it is exposed as a count rather than a bool so the template can
        render it as a counter badge directly, and so relaxing the
        constraint later does not silently change the UI contract.
        """
        return self.vault_uploads.filter(status="PENDING").count()

    @property
    def frontline_thread(self):
        """
        The FrontlineThread for this line, or None if no messages have
        been exchanged yet.

        One thread per line (F3). The unique constraint
        `unique_frontline_thread_per_line` guarantees at most one row,
        so `.first()` is safe — never `.get()` (that would raise on the
        zero-row case).

        Used by the customer's order-detail modal and the artisan's
        pending-CUSTOM-digital card, both of which want to decide
        whether to render "Ask about this line" (no thread yet) or
        "Continue conversation" (thread exists).
        """
        return self.frontline_threads.first()

    @property
    def latest_vault_upload(self):
        """
        The most recent upload for this order line, in any state.

        Used by the artisan orders dashboard to render the per-line state
        (no upload / pending / rejected / approved) and — when rejected —
        to surface the reviewer's note so the artisan knows why they need
        to re-upload.

        Sort key mirrors ProductVariation.latest_terminal_vault_upload:
        submitted_at is a monotonic auto_now_add and reliable as an
        ordering key across all states; reviewed_at is null for PENDING
        rows so cannot be the primary sort here.
        """
        return self.vault_uploads.order_by('-submitted_at').first()


class OrderVoucherUsage(models.Model):
    order               = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="voucher_usages")
    voucher             = models.ForeignKey(CustomerVoucher, on_delete=models.CASCADE)
    amount_deducted     = models.DecimalField(max_digits=10, decimal_places=2)
    created_at          = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        # 🌟 THE SNAP FIX: Cast the UUID object explicitly into a text string using str() 
        # so that your [:8] bracket slicing operator can run securely without crashing!
        voucher_uuid_str = str(self.voucher.id)
        short_voucher_id = voucher_uuid_str[:8].upper()
        
        return f"Order {self.order.order_number} - Voucher #{short_voucher_id} (-CNY {self.amount_deducted})"
    

@receiver(post_save, sender=OrderProduct)
def auto_recalculate_order_fulfillment_state(sender, instance, created, **kwargs):
    if not instance.order:
        return
    parent_order = instance.order

    # Hold_Pending orders are in an unpaid state. The fulfillment engine
    # must not touch them: it would downgrade 'Hold_Pending' to 'Processing'
    # on the very OrderProduct creates that place_order itself emits, which
    # leaves a just-created bank-hold order showing "Processing" in the admin.
    # See the 2026-12-12 walkthrough for the observed admin symptom.
    if not parent_order.is_ordered and parent_order.order_status == 'Hold_Pending':
        return

    parent_order.update_fulfillment_status()
    parent_order.save(update_fields=['order_status'])


class OrderInquiry(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='inquiries')
    message_content = models.TextField(max_length=1000)
    is_from_staff = models.BooleanField(default=False)
    
    # Updated related_name for structural clarity across your Account tables
    staff_user = models.ForeignKey(
        Account, 
        on_delete=models.SET_NULL, 
        related_name='staff_responses', 
        blank=True, 
        null=True
    )
    
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']


class TrackingNumber(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey('Order', on_delete=models.CASCADE, related_name='tracking_records')
    order_product = models.ForeignKey('OrderProduct', on_delete=models.SET_NULL, null=True, blank=True, related_name='tracking_assignments')
    
    tracking_code = models.CharField(max_length=100, unique=True, verbose_name="Tracking Number / 物流單號")
    carrier_name = models.CharField(max_length=100, blank=True, null=True, help_text="e.g., SF Express, DHL, etc. / 物流承運商名稱")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Tracking Reference"
        verbose_name_plural = "Tracking References"

    def __str__(self):
        return f"{self.carrier_name or 'Courier'}: {self.tracking_code}"

