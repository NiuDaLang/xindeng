# accounts/admin.py
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import UserProfile, UserProductList, Perk, CustomerVoucher, Address, Perk, UserPerk, ChatMessage, AdminTrapHit, LoginEvent, VoucherLedger, PerkUsage
from django.utils.html import format_html
from .evaluators import PerkEvaluator
from accounts.models import CampaignAnnouncement
from accounts.tasks import send_campaign_announcement_email_task
from django.db import transaction
from django.utils import timezone

# accounts/admin.py — ADD to existing imports
from decimal import Decimal
from datetime import timedelta

from django.db.models import Sum, Subquery, OuterRef
from django.urls import reverse

from core.policies import ABANDONED_LOCK_MINUTES
from carts.models import ProformaInvoice
from django.utils.html import format_html, format_html_join

# get user model
from django.contrib.auth import get_user_model
Account = get_user_model()

# Register your models here.
class AccountAdmin(UserAdmin):
    list_display = ('email', 'first_name', 'last_name', 'username', 'last_login', 'date_joined', 'is_active', 'receive_newsletter')
    list_display_links = ('email', 'first_name', 'last_name')
    readonly_fields = ('last_login', 'date_joined')
    ordering = ('-date_joined',)

    filter_horizontal = ()
    list_filter = ()
    fieldsets = ()


class UserProfileAdmin(admin.ModelAdmin):
    def thumbnail(self, object):
        if object.profile_picture:
            return format_html('<img src="{}" width="30" height="30" style="border-radius: 50%; object-fit: cover;">', object.profile_picture_url)
        return "No Image"
    thumbnail.short_description = 'Profile Picture'
    list_display = ('thumbnail', 'user', 'gender', 'gender_changes', 'color')


class UserProductListAdmin(admin.ModelAdmin):
    list_display = ('user', 'product_variation', 'list_type', 'added_date')


class CustomerVoucherAdmin(admin.ModelAdmin):
    """
    Lock surface for CustomerVoucher, added in Backlog 65 unit 2.

    The three lock fields (locked_amount, locked_by_session, locked_at)
    and the activity marker (last_touched_at) are lifecycle-managed by
    carts.views.apply_voucher, carts.utils._lock_vouchers_for_session /
    _unlock_vouchers_for_session, orders.utils.execute_atomic_voucher_deduction,
    and orders.tasks.check_and_expire_hold. They are READ-ONLY here on
    purpose — hand-editing them would let the admin desynchronize the
    row from the session that actually holds the lock, which is a
    fund-safety hazard the model invariants do not defend against.

    Two distinct signals, shown side-by-side, deliberately NOT merged
    (see CONSOLIDATION_HANDOFF_2026-12-10 §"Two lock sources shown on
    the dashboard"):

      * lock_state  — the CART-lock lifecycle. locked_amount > 0 means
                      a session is holding funds. ACTIVE means the
                      holder has touched the cart within
                      ABANDONED_LOCK_MINUTES; ABANDONED means it has
                      gone silent and any other session's next apply
                      will silently recover it.

      * bank_hold_total — the pending-bank-hold figure for this row's
                      OWNER, summed across their un-settled bank
                      ProformaInvoices. A row in a pending bank hold
                      has locked_amount = 0 and an already-reduced
                      balance; without this column it is
                      indistinguishable from "no locks" from the
                      CustomerVoucher row alone. The amount is
                      per-owner, not per-row, because a ProformaInvoice
                      can redeem across multiple voucher rows — so the
                      figure repeats across each of that user's rows.
                      That is intentional: it flags "this user has a
                      pending hold", which is the support question.

    See _bank_hold_q in carts/utils.py for the exact predicate this
    mirrors. If that Q is ever changed, change the Subquery below in
    lockstep, or the admin and the dashboard will disagree about
    whether a hold exists.
    """

    list_display = (
        'id_short',
        'value',
        'balance',
        'locked_amount',
        'owner',
        'lock_state',
        'last_touched_at',
        'bank_hold_total',
        'is_claimed',
        'is_used',
        'created_date',
    )
    list_display_links = ('id_short', 'value')
    list_filter = ('is_locked', 'is_used', 'is_claimed', 'source')
    search_fields = (
        'purchaser_email',
        'registered_email',
        'owner__email',
        'owner__username',
        'locked_by_session',
    )
    date_hierarchy = 'created_date'
    raw_id_fields = ('owner', 'refunded_from_order')

    # Lock fields and audit-derived fields are NOT editable — see the
    # class docstring. `bank_hold_summary` is a detail-view-only read
    # that lists the qualifying ProformaInvoices; it is not a model
    # field, so it must appear in readonly_fields to render.
    readonly_fields = (
        'id',
        'locked_amount',
        'is_locked',
        'locked_at',
        'locked_by_session',
        'last_touched_at',
        'bank_hold_summary',
        'created_date',
        'updated_date',
    )

    fieldsets = (
        ("Identity｜身份", {
            'fields': (
                'id', 'owner', 'purchaser_email', 'registered_email',
                'source', 'refunded_from_order',
            ),
        }),
        ("Balance｜餘額", {
            'fields': ('value', 'balance', 'locked_amount'),
            'description': (
                "value is the original face value. balance is what "
                "remains after any debits. locked_amount is the "
                "portion currently committed by a cart session; it is "
                "NOT deducted from balance until payment clears. "
                "available = balance − locked_amount."
            ),
        }),
        ("Cart Lock｜購物車鎖定", {
            'fields': (
                'is_locked', 'locked_at',
                'locked_by_session', 'last_touched_at',
            ),
            'description': (
                "Lifecycle-managed. A lock older than "
                f"{ABANDONED_LOCK_MINUTES} minutes without a "
                "last_touched_at refresh is recoverable by any other "
                "session's next apply. Do not hand-edit."
            ),
        }),
        ("Bank Hold｜銀行保留", {
            'fields': ('bank_hold_summary',),
            'description': (
                "Pending un-settled bank-transfer holds for this "
                "voucher's owner. These have already been debited from "
                "balance; they are a pending-refund-if-expired figure, "
                "not a spendable one. Distinct from the cart lock above."
            ),
        }),
        ("Flags｜狀態", {
            'fields': ('is_claimed', 'claimed_date', 'is_used', 'used_date'),
        }),
        ("Timestamps｜時間", {
            'fields': ('created_date', 'updated_date'),
        }),
    )

    # ── Changelist annotations ────────────────────────────────────────
    def get_queryset(self, request):
        """
        Annotate each row with this OWNER's pending-bank-hold total,
        in a single query. The Subquery mirrors carts.utils._bank_hold_q
        exactly — if that predicate changes (a new filter, a changed
        field), this must change in lockstep or the admin and the
        dashboard will disagree about whether a hold exists.

        Guest vouchers (owner IS NULL) have no ProformaInvoice.user to
        join on, so the Subquery returns NULL and the column renders
        "—". That is correct: an unclaimed guest voucher cannot have a
        pending bank hold because a bank hold requires a checkout,
        which requires a claimed voucher.
        """
        qs = super().get_queryset(request).select_related('owner', 'refunded_from_order')

        # Mirrors carts.utils._bank_hold_q exactly. The
        # payment_method="BANK_TRANSFER" filter is load-bearing: without
        # it the Subquery would also count a PayPal invoice that is
        # un-settled (transient, but possible between capture and the
        # order_settled flip) — and gotcha 135 says the admin and the
        # dashboard predicate must stay in lockstep.
        bank_hold_subq = (
            ProformaInvoice.objects
            .filter(
                user=OuterRef('owner'),
                is_ordered=True,
                payment_method="BANK_TRANSFER",
                order_settled=False,
                inventory_hold_expiry__gt=timezone.now(),
                voucher_applied__gt=0,
            )
            .values('user')
            .annotate(total=Sum('voucher_applied'))
            .values('total')
        )
        return qs.annotate(_owner_bank_hold=Subquery(bank_hold_subq))

    # ── Changelist columns ────────────────────────────────────────────
    @admin.display(description='ID', ordering='id')
    def id_short(self, obj):
        return str(obj.id)[:8] + "…"

    @admin.display(description='Lock', ordering='locked_amount')
    def lock_state(self, obj):
        """
        Cart-lock lifecycle only. A bank-hold row reads "—" here even
        though it has a non-zero bank_hold_total — the two states are
        intentionally not merged. See the class docstring and
        CONSOLIDATION_HANDOFF_2026-12-10 §"Two lock sources".

        Ordering is by locked_amount (so the biggest held rows sort
        first in either direction), not by the display string — the
        emoji would sort arbitrarily.
        """
        if obj.locked_amount is None or obj.locked_amount <= 0:
            return "—"

        now = timezone.now()
        # Fallback chain for legacy rows predating last_touched_at.
        # A row with locked_amount > 0 always has at least locked_at
        # stamped (the lock write sets it), but be defensive.
        anchor = obj.last_touched_at or obj.locked_at or obj.created_date
        if anchor is None:
            return format_html(
                '<span style="color:#b7791f;">🟡 ABANDONED</span>'
            )
        abandoned_at = anchor + timedelta(minutes=ABANDONED_LOCK_MINUTES)
        if now >= abandoned_at:
            return format_html(
                '<span style="color:#b7791f;" title="Last touched: {}">🟡 ABANDONED</span>',
                anchor.strftime('%Y-%m-%d %H:%M'),
            )
        return format_html(
            '<span style="color:#2f855a;" title="Last touched: {}">🟢 ACTIVE</span>',
            anchor.strftime('%Y-%m-%d %H:%M'),
        )

    @admin.display(description='Bank Hold', ordering='_owner_bank_hold')
    def bank_hold_total(self, obj):
        """
        Per-owner pending-bank-hold total, repeated across each of that
        user's rows. See the class docstring for why it is per-owner
        and not per-row.
        """
        total = getattr(obj, '_owner_bank_hold', None) or Decimal('0.00')
        if total <= 0:
            return "—"
        return format_html(
            '<span style="color:#2b6cb0;" '
            'title="Pending un-settled bank-transfer holds for this owner">'
            '¥{}</span>',
            f"{total:.2f}",
        )

    # ── Detail-view-only helper ───────────────────────────────────────
    @admin.display(description='Pending bank holds')
    def bank_hold_summary(self, obj):
        if not obj.owner_id:
            return format_html('{}', '<em style="color:#718096;">Guest voucher — no owner, no bank holds possible.</em>')

        holds = (
            ProformaInvoice.objects
            .filter(
                user_id=obj.owner_id,
                is_ordered=True,
                payment_method="BANK_TRANSFER",
                order_settled=False,
                inventory_hold_expiry__gt=timezone.now(),
                voucher_applied__gt=0,
            )
            .order_by('inventory_hold_expiry')
        )

        if not holds.exists():
            return format_html('{}', '<em style="color:#718096;">None.</em>')

        # Build a short list of links with amount + expiry.
        links = []
        for inv in holds:
            url = reverse(
                'admin:carts_proformainvoice_change', args=[inv.pk],
            )
            links.append(format_html(
                '<a href="{}">{}</a> — ¥{} — expires {}',
                url,
                inv.proforma_order_number or f"(no number, pk={inv.pk})",
                f"{inv.voucher_applied:.2f}",
                inv.inventory_hold_expiry.strftime('%Y-%m-%d %H:%M'),
            ))

        total = sum(inv.voucher_applied for inv in holds)
        header = format_html(
            '<strong>Total pending: ¥{}</strong><br>',
            f"{total:.2f}",
        )
        body = format_html_join('<br>', '{}', ((link,) for link in links))
        return format_html('{}{}', header, body)
    

class AddressAdmin(admin.ModelAdmin):
    list_display = ('profile', 'is_default', 'label', 'address_line_1', 'address_line_2', 'city', 'state_province_region', 'postal_code', 'country', 'is_verified_by_google', 'last_updated')


class PerkAdmin(admin.ModelAdmin):
    # 🌟 converted from tuples to list matrices for scalability
    list_display = ['code', 'discount_type', 'discount_value', 'min_spend_basis', 'family_short', 'is_active', 'enrolment_mode', 'valid_to', 'uses_count']
    list_filter = ['discount_type', 'is_active', 'enrolment_mode', 'funding_source', 'min_spend_basis', 'perk_family']
    search_fields = ['code', 'description']
    
    readonly_fields = ['created_at', 'updated_at']
    
    fieldsets = [
        ['General Info', {'fields': ['code', 'description', 'featured_image', 'is_active', 'is_member_exclusive']}],
        ['Discount Settings', {'fields': ['discount_type', 'discount_value', 'min_spending_requirement', 'min_spend_basis']}],
        ['Funding Attribution｜折扣承擔', {
            'fields': ['funding_source', 'platform_funding_share_pct'],
            'description': (
                "Who bears the discount. PLATFORM = platform marketing spend. "
                "ARTISAN = reduces the artisan's payout. SPLIT = divide by platform_funding_share_pct."
            )
        }],
        ['Campaign Enrolment｜活動報名', {
            'fields': ['enrolment_mode', 'enrolment_deadline', 'perk_family'],
            'description': (
                "OPT_IN_BY_ARTISAN requires the artisan to explicitly enrol in the "
                "campaign via their dashboard. ENFORCED applies automatically. "
                "NONE is for public codes like NEW_MEMBER. "
                "perk_family groups non-stackable codes — leave blank for a unique code."
            )
        }],
        ['Usage & Validity', {'fields': ['valid_from', 'valid_to', 'max_uses', 'uses_count']}],
        ['Timestamps', {'fields': ['created_at', 'updated_at']}],
    ]

    @admin.display(description='Family')
    def family_short(self, obj):
        return (obj.perk_family[:12] + '…') if len(obj.perk_family or '') > 12 else (obj.perk_family or '—')    

    def save_model(self, request, obj, form, change):
        """
        Cleans any latent database F() expressions before saving the form data,
        ensuring that manual edits to uses_count always overwrite code tracking fields safely.
        """
        if hasattr(obj.uses_count, 'resolve_expression'):
            obj.uses_count = form.cleaned_data.get('uses_count', 0)
        super().save_model(request, obj, form, change)
        

class UserPerkAdmin(admin.ModelAdmin):
    list_display = ('unique_code', 'user', 'perk', 'is_used', 'used_at', 'check_eligibility')
    list_filter = ('is_used', 'perk')
    search_fields = ('unique_code', 'user__username', 'user__email', 'perk__code')
    readonly_fields = ('unique_code', 'used_at')
    raw_id_fields = ('user', 'perk') # Better for performance if you have many users

    def check_eligibility(self, obj):
        """
        Uses your PerkEvaluator to show real-time eligibility in the list view.
        """
        is_eligible = PerkEvaluator.get_eligibility_status(obj.user, obj.perk)
        if is_eligible == "VALID":
            return "✅ Eligible"
        return "❌ Ineligible / Expired"
    
    check_eligibility.short_description = 'Evaluator Status'


class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('id', 'sender', 'receiver', 'content', 'image', 'timestamp', 'is_read')


admin.site.register(Account, AccountAdmin)
admin.site.register(UserProfile, UserProfileAdmin)
admin.site.register(UserProductList, UserProductListAdmin)
admin.site.register(Perk, PerkAdmin)
admin.site.register(CustomerVoucher, CustomerVoucherAdmin)
admin.site.register(Address, AddressAdmin)
admin.site.register(UserPerk, UserPerkAdmin)
admin.site.register(ChatMessage, ChatMessageAdmin)


@admin.register(AdminTrapHit)
class AdminTrapHitAdmin(admin.ModelAdmin):
    list_display = ("created_at", "ip", "method", "path", "submitted_username", "submitted_password_present")
    list_filter = ("method", "created_at")
    search_fields = ("ip", "user_agent", "submitted_username", "path")
    readonly_fields = ("ip", "user_agent", "path", "method", "submitted_username", "submitted_password_present", "created_at")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(LoginEvent)
class LoginEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "email_attempted", "ip")
    list_filter = ("created_at",)
    search_fields = ("email_attempted", "ip", "user_agent", "user__email", "user__username")
    readonly_fields = ("user", "email_attempted", "ip", "user_agent", "created_at")
    date_hierarchy = "created_at"
    raw_id_fields = ("user",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(CampaignAnnouncement)
class CampaignAnnouncementAdmin(admin.ModelAdmin):
    list_display = (
        'perk',
        'subject',
        'recipient_scope',
        'send_count',
        'last_sent_at',
        'created_at',
    )
    list_filter = ('recipient_scope', 'perk', 'created_at')
    search_fields = ('subject', 'perk__code')
    readonly_fields = ('last_sent_at', 'send_count', 'created_at', 'created_by')

    fieldsets = (
        ("Campaign｜活動", {
            'fields': ('perk',),
        }),
        ("Announcement Content｜公告內容", {
            'fields': ('subject', 'body'),
        }),
        ("Recipients｜收件對象", {
            'fields': ('recipient_scope',),
            'description': (
                "ELIGIBLE_ARTISANS: only artisans with a commission-bearing, "
                "not-on-sale variation on a Published product. "
                "ALL_VERIFIED_ARTISANS: every verified artisan."
            ),
        }),
        ("Send History｜發送記錄", {
            'fields': ('send_count', 'last_sent_at', 'created_at', 'created_by'),
            'classes': ('collapse',),
        }),
    )

    actions = ['send_announcement_action']

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    @admin.action(description="📨 Send to recipients (blind re-send)")
    def send_announcement_action(self, request, queryset):
        queued = 0
        for announcement in queryset:
            announcement_id = announcement.id
            transaction.on_commit(
                lambda aid=announcement_id:
                    send_campaign_announcement_email_task.delay(aid)
            )
            queued += 1
        self.message_user(
            request,
            f"Queued {queued} announcement(s) for dispatch.",
        )


@admin.register(VoucherLedger)
class VoucherLedgerAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'voucher_link', 'entry_type', 'amount', 'balance_after', 'reference_order_link')
    list_filter = ('entry_type', 'created_at')
    search_fields = ('voucher__id', 'reference_order__order_number', 'voucher__purchaser_email')
    readonly_fields = ('voucher', 'amount', 'balance_after', 'entry_type', 'reference_order', 'created_at')
    
    def voucher_link(self, obj):
        if obj.voucher:
            from django.urls import reverse
            from django.utils.html import format_html
            url = reverse('admin:accounts_customervoucher_change', args=[obj.voucher.id])
            return format_html('<a href="{}">{}</a>', url, str(obj.voucher.id)[:8])
        return "-"
    voucher_link.short_description = "Voucher ID"

    def reference_order_link(self, obj):
        if obj.reference_order:
            from django.urls import reverse
            from django.utils.html import format_html
            url = reverse('admin:orders_order_change', args=[obj.reference_order.id])
            return format_html('<a href="{}">{}</a>', url, obj.reference_order.order_number)
        return "-"
    reference_order_link.short_description = "Order"

    # Protect the immutable audit log
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PerkUsage)
class PerkUsageAdmin(admin.ModelAdmin):
    list_display = (
        'reserved_at', 'user', 'perk', 'session_key_short',
        'expires_at', 'consumed_at', 'cancelled_at', 'state',
    )
    list_filter = ('perk', 'reserved_at')
    search_fields = ('user__username', 'user__email', 'perk__code', 'session_key')
    readonly_fields = (
        'user', 'perk', 'session_key', 'reserved_at',
        'expires_at', 'consumed_at', 'cancelled_at',
    )
    raw_id_fields = ('user', 'perk')
    date_hierarchy = 'reserved_at'

    def session_key_short(self, obj):
        return (obj.session_key or "")[:12] + "…" if obj.session_key else "—"
    session_key_short.short_description = "Session"

    def state(self, obj):
        if obj.consumed_at:
            return "✅ consumed"
        if obj.cancelled_at:
            return "⊘ cancelled"
        if obj.expires_at and obj.expires_at < timezone.now():
            return "⏱ expired"
        return "🔒 active"
    state.short_description = "State"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Allow deletion for testing walkthrough cleanup only. If you
        # want the audit trail immutable in production, flip this to
        # False and use a management command for cleanup instead.
        return True