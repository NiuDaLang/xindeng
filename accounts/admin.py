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
    list_display = ('id', 'value', 'balance', 'owner', 'purchaser_email', 'registered_email', 'is_claimed', 'claimed_date', 'is_used', 'used_date', 'created_date', 'updated_date')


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