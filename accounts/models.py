# accounts/models.py
import uuid
from django.db import models, transaction
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from .data import AREA_CODE, GENDER, BLOOD, COLOR, DESTINATIONS_FOR_INPUT, LABEL, CUSTOMER_GROUP
from store.models import Product, ProductVariation
from django.core.validators import MinValueValidator
from django.conf import settings
from django.utils import timezone
from django.contrib.sites.shortcuts import get_current_site
from django.urls import reverse
from datetime import date, timedelta
import random
import string
from decimal import Decimal
from django.db.models import F, Q
from datetime import timedelta
from PIL import Image
import io
from django.core.files.base import ContentFile
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django_ckeditor_5.fields import CKEditor5Field


# Create your models here.
class MyAccountManager(BaseUserManager):
    def create_user(self, username, email, receive_newsletter, password=None, **extra_fields):
        if not email:
            raise ValueError("請提供郵箱 | User must have an email address")

        # if not username:
        #     raise ValueError("請提供用戶名 | User must have an username")

        user = self.model(
            email=self.normalize_email(email),
            username=username,
            receive_newsletter=receive_newsletter,
            **extra_fields
        )

        user.set_password(password)
        user.save(using=self._db)
        return user
    
    def create_superuser(self, email, username, password, first_name=None, **extra_fields):
        user = self.create_user(
            email=self.normalize_email(email),
            username=username,
            password=password,
            receive_newsletter=False,
        )
        user.is_admin = True
        user.is_active = True
        user.is_staff = True
        user.is_superadmin = True
        user.save(using=self._db)
        return user


class Account(AbstractBaseUser):
    first_name          = models.CharField(blank=True, null=True, max_length=50)
    last_name           = models.CharField(blank=True, null=True, max_length=50)
    username            = models.CharField(max_length=50, unique=True)
    email               = models.EmailField(max_length=100, unique=True)
    mobile_area         = models.CharField(blank=True, null=True, max_length=15)
    mobile_number       = models.CharField(blank=True, null=True, max_length=40)
    receive_newsletter  = models.BooleanField(default=True)

    # required
    date_joined         = models.DateTimeField(auto_now_add=True)
    last_login          = models.DateTimeField(auto_now_add=True)
    is_admin            = models.BooleanField(default=False)
    is_staff            = models.BooleanField(default=False)
    is_active           = models.BooleanField(default=False)
    is_superadmin       = models.BooleanField(default=False)

    USERNAME_FIELD      = "email"
    REQUIRED_FIELDS     = ["username"]

    objects = MyAccountManager()

    def __str__(self):
        return self.email
    
    def has_perm(self, perm, obj=None):
        return self.is_admin
    
    def has_module_perms(self, add_label):
        return True
    
    @property
    def default_address(self):
        return self.profile.addresses.filter(is_default=True).first()


class LoginEvent(models.Model):
    """Successful storefront login events, for audit/anomaly review."""
    user = models.ForeignKey(
        "accounts.Account",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="login_events",
    )
    email_attempted = models.CharField(max_length=254, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Login event"
        verbose_name_plural = "Login events"
        indexes = [models.Index(fields=["created_at"])]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} — {self.email_attempted or self.user_id} from {self.ip or '—'}"


class AdminTrapHit(models.Model):
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    path = models.CharField(max_length=255, blank=True)
    method = models.CharField(max_length=10, blank=True)
    submitted_username = models.CharField(max_length=100, blank=True)
    submitted_password_present = models.BooleanField(default=False)
    
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Admin trap hit"
        verbose_name_plural = "Admin trap hits"
        indexes = [models.Index(fields=["created_at"])]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} — {self.ip or '—'} — {self.submitted_username or '(no username)'}"
    

class UserProfile(models.Model):
    user                = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile')
    profile_picture     = models.ImageField(upload_to='userprofile/', blank=True, null=True)
    dob                 = models.DateField(blank=True, null=True)
    gender              = models.CharField(blank=True, max_length=10, choices=GENDER)
    blood_type          = models.CharField(blank=True, max_length=15, choices=BLOOD)
    color               = models.CharField(blank=True, max_length=15, choices=COLOR)
    gender_changes      = models.PositiveSmallIntegerField(
                            default=0,
                            help_text=(
                                "Number of times the user has changed their gender field. "
                                "At 3+ the FEMALE_ONLY perk family is permanently locked "
                                "for this account (P-3 in the 2026-11-30 addendum), to "
                                "deter the perk from being used by repeated flipping. "
                                "Incremented by save() whenever the stored value changes."
                            ),
                          )

    def save(self, *args, **kwargs):
        """
        Increment gender_changes when the stored gender changes.

        Read the previous value from the DB, not from the in-memory
        instance — a form will not touch the in-memory instance's
        gender_changes field, so it arrives at save() with the value
        that was loaded at fetch time. Comparing against the DB
        value is what catches the actual edit.

        Only increments when the value actually differs. First-time
        set (old="" -> new="FEMALE") counts, because the profile is
        the source of truth for the lockout and a user should not be
        able to establish a gender in the first place and then flip
        it three times for free.

        This is a user-facing counting rule, not a security boundary:
        a determined user can flip through the admin. The point is to
        make the *common* case (a user changing their mind twice and
        then trying for a third) visibly rate-limited.
        """
        if self.pk:
            previous = (
                UserProfile.objects
                .filter(pk=self.pk)
                .values_list("gender", flat=True)
                .first()
            )
            if previous is not None and previous != self.gender:
                self.gender_changes = (self.gender_changes or 0) + 1
        super().save(*args, **kwargs)

    def __str__(self):
        return self.user.username

    def get_completion_percentage(self):
        # Define the fields required for full personalization
        account_fields = ['first_name', 'last_name', 'mobile_number']
        profile_fields = ['dob', 'gender', 'profile_picture', 'blood_type', 'color']
        address_fields = ['address_line_1', 'country']

        filled_count = 0
        total_fields = len(account_fields) + len(profile_fields) + len(address_fields)

        for field in account_fields:
            if getattr(self.user, field):
                filled_count += 1

        for field in profile_fields:
            val = getattr(self, field)
            if val:
                # Legacy rows may still store the default path as their value.
                if field == 'profile_picture' and 'default.png' in str(val):
                    continue
                filled_count += 1

        addr = self.addresses.filter(is_default=True).first()
        if addr:
            for field in address_fields:
                if getattr(addr, field):
                    filled_count += 1
        
        if total_fields == 0: return 0

        return int((filled_count / total_fields) * 100)

    @property
    def profile_picture_url(self):
        if self.profile_picture:
            return self.profile_picture.url     # .url on the FIELD, not the property
        from django.templatetags.static import static
        return static('userprofile/default.png')    


class Address(models.Model):
    # 1. Ownership & Labeling
    profile                 = models.ForeignKey(UserProfile, on_delete=models.CASCADE, related_name='addresses')  # This is key for easy lookups
    label                   = models.CharField(max_length=50, choices=LABEL, blank=True, null=True)
    is_default              = models.BooleanField(default=False)
    recipient_first_name    = models.CharField(blank=True, null=True, max_length=50)
    recipient_last_name     = models.CharField(blank=True, null=True, max_length=50)
    mobile_area             = models.CharField(blank=True, null=True, max_length=15)
    mobile_number           = models.CharField(blank=True, null=True, max_length=40)

    # 2. The "Human Readable" Block (Always Required for Manual/Global entry)
    # These are used as the fallback if Google API data is incomplete.
    address_line_1          = models.CharField(max_length=255, blank=True, null=True) # St, Apt, Suite, Landmark
    address_line_2          = models.CharField(max_length=255, blank=True, null=True)
    city                    = models.CharField(max_length=100, blank=True, null=True)
    state_province_region   = models.CharField(max_length=100, blank=True, null=True)
    china_province          = models.CharField(max_length=100, blank=True) # New field
    country                 = models.CharField(max_length=2, choices=DESTINATIONS_FOR_INPUT, default="", blank=False) # ISO 3166-1 alpha-2 (e.g., 'US', 'FR')
    postal_code             = models.CharField(max_length=20, blank=True, null=True) # Optional for global

    # 3. Google API Specifics (Optional/Nullable)
    # If the user uses the Google Autocomplete, these get filled.
    google_place_id         = models.CharField(max_length=255, blank=True, null=True, db_index=True)
    latitude                = models.DecimalField(max_digits=12, decimal_places=6, blank=True, null=True)
    longitude               = models.DecimalField(max_digits=12, decimal_places=6, blank=True, null=True)
    
    # 4. Verification Metadata
    is_verified_by_google   = models.BooleanField(default=False)
    created_at              = models.DateTimeField(auto_now_add=True)
    last_updated            = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Addresses"

    def __str__(self):
        country = next((t[1] for t in DESTINATIONS_FOR_INPUT if t[0] == self.country), 'Earth')
        fields = [self.address_line_1, self.address_line_2, self.city, self.state_province_region, country, self.postal_code]
        valid_fields = [str(f).strip() for f in fields if f and str(f).strip()]
        return ", ".join(valid_fields)
    
    def save(self, *args, **kwargs):
        # Use an atomic transaction to prevent race conditions
        # Enforce funding-source consistency on programmatic saves too.
        # Keep in sync with clean() below — clean() gives nicer admin
        # field-level errors; save() closes the programmatic path.
        with transaction.atomic():
            # 1. If this is the account's first address, mark it as default automatically
            if not Address.objects.filter(profile=self.profile).exists():
                self.is_default = True

            # 2. If this address is being set as default, unset all others for this account
            if self.is_default:
                Address.objects.filter(profile=self.profile, is_default=True).update(is_default=False)
            super().save(*args, **kwargs)

    @property
    def full_address(self):
        country = next((t[1] for t in DESTINATIONS_FOR_INPUT if t[0] == self.country), 'Earth')
        fields = [self.address_line_1, self.address_line_2, self.city, self.state_province_region, country, self.postal_code]
        valid_fields = [str(f).strip() for f in fields if f and str(f).strip()]
        return ", ".join(valid_fields)
    

class UserProductList(models.Model):
    LIST_TYPE_CHOICES = (
        ('WISHLIST', '願望清單 | Wishlist'),
        ('FAVORITE', '收藏清單 | Favorite'),
    )
    user                = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='product_lists')
    product_variation   = models.ForeignKey(ProductVariation, on_delete=models.CASCADE, related_name='product_lists')
    list_type           = models.CharField(max_length=10, choices=LIST_TYPE_CHOICES)
    added_date          = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'product_variation', 'list_type'],
                name='unique_user_product_variation_list_constraint'
            )
        ]
        verbose_name = 'User_Product_List'
        verbose_name_plural = 'User_Product_Lists'

    def __str__(self):
        return f"{self.user.username}'s {self.list_type} - {self.product_variation}"
    

class Perk(models.Model):
    DISCOUNT_TYPE_CHOICES = (
        ("percentage", "Percentage Off"),
        ("fixed_amount", "Fixed Amount Off"),
    )

    code                        = models.CharField(max_length=50, unique=True)
    is_member_exclusive         = models.BooleanField(default=False, help_text="If True, guests cannot apply this code during checkout.")
    description                 = models.TextField()
    discount_type               = models.CharField(max_length=20, choices=DISCOUNT_TYPE_CHOICES, default="percentage")
    discount_value              = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    featured_image              = models.ImageField(upload_to="perks", blank=True, null=True)
    is_active                   = models.BooleanField(default=True)
    valid_from                  = models.DateTimeField()
    valid_to                    = models.DateTimeField(null=True, blank=True)
    min_spending_requirement    = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], blank=True, null=True)
    max_uses                    = models.PositiveIntegerField(null=True, blank=True)
    uses_count                  = models.PositiveIntegerField(default=0)
    created_at                  = models.DateTimeField(auto_now_add=True)
    updated_at                  = models.DateTimeField(auto_now=True)

    enrolment_deadline          = models.DateTimeField(
                                    null=True, blank=True,
                                    help_text=(
                                        "Artisans who opt in before this deadline are eligible. "
                                        "After the deadline, no new opt-ins are accepted for this "
                                        "campaign. Only meaningful when enrolment_mode=OPT_IN_BY_ARTISAN."
                                    ),
                                  )


    class MinSpendBasis(models.TextChoices):
        PARTICIPATING_LINES = 'PARTICIPATING', 'Participating lines only'
        CART_TOTAL          = 'CART_TOTAL',    'Full cart subtotal (percentage discount only)'

    min_spend_basis = models.CharField(
        max_length=20,
        choices=MinSpendBasis.choices,
        default=MinSpendBasis.PARTICIPATING_LINES,
        help_text=(
            "Which aggregate min_spending_requirement is measured against. "
            "PARTICIPATING_LINES: only lines whose variation passes "
            "line_participates_in_platform_perk (the discount base is "
            "always the participating-lines subtotal per P-9d Semantics A, "
            "regardless of this field). "
            "CART_TOTAL: the full cart subtotal — a campaign marked 'on ALL' "
            "that wants spend elsewhere in the cart to count toward the "
            "threshold. Only permitted for percentage discounts; a "
            "fixed_amount campaign gated on the full cart total could "
            "exceed the participating-lines subtotal and over-discount."
        ),
    )

    perk_family = models.CharField(
        max_length=50,
        blank=True,
        default="",
        db_index=True,
        help_text=(
            "Non-stacking group. Two active codes with the same non-empty "
            "perk_family cannot be applied to the same order (P-6). An "
            "empty string means 'unique to this code' — an empty family "
            "never blocks anything. Used, for example, by seasonal "
            "campaigns where BETA_SALE_2026 and BETA_SALE_2026_EXTRA are "
            "alternatives, not stackable."
        ),
    )

    def __str__(self):
        return f"code name: {self.code}"
    
    def is_within_validity_period(self):
        now = timezone.now()
        return (
            self.valid_from <= now and
            (self.valid_to is None or self.valid_to >= now) and
            (self.max_uses is None or self.uses_count < self.max_uses)
        )
    
    def has_available_uses(self):
        if self.max_uses is None:
            return True
        return self.uses_count < self.max_uses
    
    @transaction.atomic
    def increment_usage(self):
        """
        Safely increments the uses_count for this perk.
        Refetches the latest data to ensure we haven't hit the limit.
        """
        # Lock the row for update to prevent race conditions
        perk = Perk.objects.select_for_update().get(pk=self.pk)
        if perk.has_available_uses():
            perk.uses_count = F('uses_count') + 1
            perk.save(update_fields=['uses_count'])
            return True
        return False
    
    @property
    def discount_rate(self):
        if self.discount_type == "percentage":
            return f"{self.discount_value}%"
        return f"¥{self.discount_value}"

    @property
    def chinese_disc_rate(self):
        if self.discount_type == "percentage":
            # 1. Calculate remaining (e.g. 100 - 20 = 80.00)
            rate = Decimal('100') - self.discount_value
            
            # 2. Normalize to strip trailing zeros (80.00 -> 80, 87.50 -> 87.5)
            # 3. Use :f to ensure we NEVER get '8E+1' scientific notation
            clean_rate = format(rate.normalize(), 'f')
            
            # 4. Apply Chinese "Zhé" Logic:
            # If it's a multiple of 10 (80, 70, 90), we use the first digit (8, 7, 9)
            # If it's not (85, 87.5), we remove the decimal point (85, 875)
            if float(clean_rate) % 10 == 0 and '.' not in clean_rate:
                final_val = str(int(float(clean_rate) / 10))
            else:
                final_val = clean_rate.replace('.', '')
                
            return f"{final_val}折"
        
        return f"減 ¥{self.discount_value.normalize():f}"

    @property
    def formatted_expiry(self):
        if self.valid_to:
            # %-m and %-d remove leading zeros (e.g., 03 -> 3)
            # Use %m and %d if you prefer 2026-03-31
            return f'Expiry｜有效至 {self.valid_to.strftime("%Y-%-m-%-d")}'
        return "No Expiry｜不限時"
   
    @property
    def split_description(self):
        """Splits by [lg] and returns a dict with fallback"""
        parts = self.description.split('[lg]')
        return {
            'en': parts[0].strip(),
            'cn': parts[1].strip() if len(parts) > 1 else parts[0].strip()
        }

    @property
    def desc_en(self): return self.split_description['en']

    @property
    def desc_cn(self): return self.split_description['cn']

    @property
    def remaining_uses(self):
        if self.max_uses is None:
            return None # Unlimited
        return self.max_uses - self.uses_count
    
    @property
    def safe_min_spending(self):
        return self.min_spending_requirement or 0

    @property
    def safe_featured_image_url(self):
        """
        The featured image URL, or a static fallback if no image is set
        OR the storage layer cannot resolve the stored name.

        Mirrors Product.safe_image_url (store/models.py). Templates use
        this instead of `perk.featured_image.url` directly — ImageField
        raises ValueError when the field is empty, which 500s the whole
        dashboard_offers page (the --dynamic-bg url() in the coupon card
        evaluates the field unconditionally).

        The default lives at static/images/default-perk.webp, already
        present in the tree.

        Do NOT use ImageField.default= for this. The default is a
        MEDIA_ROOT-relative path (uploads go to perks/), not a static()
        URL, and writing a fake path into every new Perk would make an
        un-uploaded image look populated. The property is the right
        layer.
        """
        if self.featured_image:
            try:
                return self.featured_image.url
            except ValueError:
                pass
        from django.templatetags.static import static
        return static('images/default-perk.webp')

    class FundingSource(models.TextChoices):
        PLATFORM = 'PLATFORM', 'Platform-funded'
        ARTISAN  = 'ARTISAN',  'Artisan-funded (price-based)'
        SPLIT    = 'SPLIT',    'Split (platform + artisan)'

    funding_source = models.CharField(
        max_length=10,
        choices=FundingSource.choices,
        default=FundingSource.PLATFORM,
        help_text=(
            "Who bears this discount. PLATFORM: full discount is the "
            "platform's marketing spend. ARTISAN: full discount reduces "
            "the artisan's proceeds. SPLIT: split by platform_funding_share_pct. "
            "See ArtisanSettlementLine.discount_absorbed_by_{artisan,platform}."
        ),
    )
    platform_funding_share_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('100.00'),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text=(
            "Only meaningful for SPLIT. Platform's share of the discount "
            "(0-100). The artisan absorbs the remainder."
        ),
    )

    class EnrolmentMode(models.TextChoices):
        NONE = 'NONE', 'No enrolment required (public code)'
        OPT_IN_BY_ARTISAN = 'OPT_IN_BY_ARTISAN', 'Artisan must opt in'
        ENFORCED = 'ENFORCED', 'Enforced (all eligible SKUs participate)'

    enrolment_mode = models.CharField(
        max_length=20,
        choices=EnrolmentMode.choices,
        default=EnrolmentMode.NONE,
        help_text=(
            "NONE: perk applies to all eligible SKUs (e.g. NEW_MEMBER codes). "
            "OPT_IN_BY_ARTISAN: perk applies only to SKUs whose artisan "
            "explicitly opted in via VariationCampaignEnrolment. "
            "ENFORCED: perk applies to all eligible SKUs regardless of "
            "artisan preference."
        ),
    )
    enrolment_deadline = models.DateTimeField(
        null=True, blank=True,
        help_text=(
            "Artisans who opt in before this deadline are eligible. "
            "After the deadline, no new opt-ins are accepted for this "
            "campaign. Only meaningful when enrolment_mode=OPT_IN_BY_ARTISAN."
        ),
    )

    def save(self, *args, **kwargs):
        errors = {}
        if (self.funding_source == self.FundingSource.PLATFORM
                and self.platform_funding_share_pct != Decimal('100.00')):
            errors['platform_funding_share_pct'] = (
                "For PLATFORM funding, platform_funding_share_pct must be 100."
            )
        if (self.funding_source == self.FundingSource.ARTISAN
                and self.platform_funding_share_pct != Decimal('0.00')):
            errors['platform_funding_share_pct'] = (
                "For ARTISAN funding, platform_funding_share_pct must be 0."
            )
        # Mirror of the P-9b guards in clean(). save() is the last line of
        # defence for fixtures / data migrations / shell writes that do not
        # call full_clean(). See clean() for the rationale.
        if (self.min_spend_basis == self.MinSpendBasis.CART_TOTAL
                and self.discount_type != 'percentage'):
            errors['min_spend_basis'] = (
                "A fixed-amount discount cannot use CART_TOTAL basis: the "
                "discount could exceed the participating-lines subtotal. "
                "Use PARTICIPATING_LINES or switch the discount to percentage."
            )
        if (self.discount_type == 'fixed_amount'
                and self.min_spend_basis != self.MinSpendBasis.PARTICIPATING_LINES):
            errors['min_spend_basis'] = (
                "Fixed-amount discounts must use PARTICIPATING_LINES basis."
            )
        if errors:
            raise ValidationError(errors)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = {}
        if (self.funding_source == self.FundingSource.PLATFORM
                and self.platform_funding_share_pct != Decimal('100.00')):
            errors['platform_funding_share_pct'] = (
                "For PLATFORM funding, platform_funding_share_pct must be 100."
            )
        if (self.funding_source == self.FundingSource.ARTISAN
                and self.platform_funding_share_pct != Decimal('0.00')):
            errors['platform_funding_share_pct'] = (
                "For ARTISAN funding, platform_funding_share_pct must be 0."
            )
        # P-9b: CART_TOTAL basis is a percentage-only option. A fixed-
        # amount discount gated on the full cart subtotal could exceed the
        # participating-lines subtotal, which is where the discount is
        # actually applied (Semantics A, P-9d). Enforce the pairing at both
        # ends so a data migration or a fixture that bypasses the admin
        # form cannot create the forbidden combination.
        if (self.min_spend_basis == self.MinSpendBasis.CART_TOTAL
                and self.discount_type != 'percentage'):
            errors['min_spend_basis'] = (
                "A fixed-amount discount cannot use CART_TOTAL basis: the "
                "discount could exceed the participating-lines subtotal. "
                "Use PARTICIPATING_LINES or switch the discount to percentage."
            )
        if (self.discount_type == 'fixed_amount'
                and self.min_spend_basis != self.MinSpendBasis.PARTICIPATING_LINES):
            errors['min_spend_basis'] = (
                "Fixed-amount discounts must use PARTICIPATING_LINES basis."
            )
        if errors:
            raise ValidationError(errors)

      
# ####### IMPORTANT ########
# 3. Handling "General Sales" (Non-Member)
# For your general promotions (e.g., XMAS2024), you don't need a UserPerk record. Your checkout logic should check both:
# Is it a Global Code? Search the Perk model directly for the string entered. If found and is_active, apply it.
# Is it a Personal Code? Search the UserPerk model for the numeric code entered. If found, check is_used and the evaluator.
# ####### IMPORTANT ########

class UserPerk(models.Model):
    user = models.ForeignKey(Account, on_delete=models.CASCADE)
    perk = models.ForeignKey(Perk, on_delete=models.CASCADE)
    is_used = models.BooleanField(default=False)
    used_at = models.DateTimeField(null=True, blank=True)
    # Optional: store a unique code if not using the global perk code
    unique_code = models.CharField(max_length=20, unique=True, null=True, blank=True)

    # 🔒 THE LOCK LIFECYCLE MECHANICS
    is_locked = models.BooleanField(default=False)
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by_session = models.CharField(max_length=255, null=True, blank=True)

    def is_currently_locked(self):
        """Checks if a lock is active and still within its valid 15-minute window."""
        if not self.is_locked or not self.locked_at:
            return False
        # Automatic timeout lock releases after 15 minutes of inactivity
        return timezone.now() < self.locked_at + timezone.timedelta(minutes=15)

    def __str__(self):
        if self.is_used:
            return f"{self.perk} - used; user_code: {self.unique_code}"
        else:
            return f"{self.perk} - unused; user_code: {self.unique_code}"

    def save(self, *args, **kwargs):
        if self.used_at is not None and not self.is_used:
            self.is_used = True

        if not self.unique_code:
            self.unique_code = self.generate_numeric_code()
        super().save(*args, **kwargs)

    def generate_numeric_code(self, attempt=1):
        """Generates an un-sliced numeric tracking code protecting key limits."""
        if attempt > 10:
            raise Exception("Could not generate a unique perk code after 10 attempts.")

        # 🌟 Import local Python dependencies cleanly inside the execution scope

        # Use full string parameters instead of slicing strings at 3 characters
        prefix = str(self.perk.id).zfill(3)
        user_part = str(self.user.id).zfill(3)
        random_part = ''.join(random.choices(string.digits, k=8))

        code = f"{prefix}{user_part}{random_part}"

        # Collision check logic pass
        if UserPerk.objects.filter(unique_code=code).exists():
            return self.generate_numeric_code(attempt + 1)
        return code
        
    @property
    def personalized_expiry(self):
        code = self.perk.code.upper()

        if "NEW_MEMBER" in code:
            # 30 days from registration
            return self.user.date_joined + timedelta(days=30)
        
        if "BIRTHDAY" in code:
            dob = self.user.profile.dob
            if not dob:
                return None
            today = date.today()
            try:
                this_year_bday = dob.replace(year=today.year)
            except ValueError: # Handle Feb 29th on non-leap years
                this_year_bday = dob.replace(year=today.year, day=28)

            # If the 14-day window for this year has already passed, 
            # the perk isn't "eligible" anyway, but for the countdown 
            # we target the end of the current window:
            expiry_date = this_year_bday + timedelta(days=14)

            # Convert date to aware datetime for the countdown
            return timezone.make_aware(timezone.datetime.combine(expiry_date, timezone.datetime.max.time()))
    
        return self.perk.valid_to

    @property
    def formatted_personalized_expiry(self):
        """
        Returns a cleanly formatted string of the user's personalized expiry date.
        Ensures absolute structural symmetry with static perk expiration metrics.
        """
        expiry_date = self.personalized_expiry # Invokes your complex custom date-joins or birthday calculations
        
        if expiry_date:
            # Check if it returned an aware datetime or raw date object, then string-format
            # %-m and %-d remove leading zeros (e.g., 2026-03-31) perfectly matching your style
            try:
                return f'Expiry｜有效至 {expiry_date.strftime("%Y-%-m-%-d")}'
            except AttributeError:
                # Fallback wrapper if it returned a standard datetime.date object instead of datetime
                return f'Expiry｜有效至 {expiry_date.strftime("%Y-%m-%d")}'
                
        return "No Expiry｜不限時"


class PerkUsage(models.Model):
    """
    Reservation row for a global Perk code at apply time.

    Complements UserPerk (which is the personal tracking-code table).
    UserPerk exists for codes issued *to* the user; PerkUsage exists
    for codes the user finds or is sent, where there is no per-user
    allocation to reserve against but we still need to prevent
    double-claim.

    Lifecycle:

      1. apply_offer succeeds for a global code -> one PerkUsage row
         is created with session_key = request.session.session_key,
         expires_at = now + PERK_LOCK_MINUTES. The evaluator will
         return RESERVED_BY_OTHER for any *other* session that tries
         to apply the same code for the same user in that window.

      2. User checks out (PayPal or bank transfer) ->
         mark_off_perk_at_checkout sets consumed_at. The row is
         permanent; it is the audit trail that this session claimed
         this code for this user at this time.

      3. User's hold expires / order is cancelled ->
         reverse_perk_usage_at_cancellation sets cancelled_at. The
         row remains, permanently marked cancelled.

      4. Session ends before checkout -> expires_at passes; the row
         remains unset-but-expired. A stale-row sweeper (future
         backlog item) can prune rows where expires_at < now() and
         consumed_at IS NULL and cancelled_at IS NULL after a grace
         period. Until then they are inert: the partial unique
         constraint only fires on active rows.

    Concurrency invariant:

      UniqueConstraint on (user, perk) WHERE consumed_at IS NULL
      AND cancelled_at IS NULL. At most one *active* reservation per
      (user, perk) at any instant. Two sessions racing the same
      user+perk will hit the constraint; the loser's apply_offer
      catches IntegrityError and returns RESERVED_BY_OTHER.

      This is what closes Case 2 (concurrent PayPal checkouts) —
      two tabs of the same user account cannot both hold the same
      perk reservation simultaneously.

    Cross-check with UserPerk:

      UserPerk already carries is_locked / locked_at / locked_by_session
      for the *same* invariant on personal codes. PerkUsage is the
      global-code sibling. They are deliberately separate tables —
      UserPerk rows have a unique_code issued to a specific user
      (one row per coupon), whereas PerkUsage rows are ephemeral
      reservations against a single Perk row (many rows per perk,
      at most one active per user).

    Perk-family non-stacking (P-6) is enforced at apply time, not
    here. The evaluator consults Perk.perk_family to refuse a second
    code in the same family; PerkUsage only tracks whether *this*
    code's reservation is active.
    """

    user          = models.ForeignKey(
                        Account, on_delete=models.CASCADE,
                        related_name='perk_usages',
                    )
    perk          = models.ForeignKey(
                        Perk, on_delete=models.CASCADE,
                        related_name='usages',
                    )
    session_key   = models.CharField(max_length=255, db_index=True)
    reserved_at   = models.DateTimeField(auto_now_add=True)
    expires_at    = models.DateTimeField(db_index=True)
    consumed_at   = models.DateTimeField(null=True, blank=True)
    cancelled_at  = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['perk', 'session_key', 'expires_at']),
            models.Index(fields=['user', 'perk', 'expires_at']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'perk'],
                condition=Q(consumed_at__isnull=True, cancelled_at__isnull=True),
                name='unique_active_perk_reservation_per_user',
            ),
        ]
        verbose_name = 'Perk usage'
        verbose_name_plural = 'Perk usages'

    def __str__(self):
        state = (
            "consumed" if self.consumed_at
            else "cancelled" if self.cancelled_at
            else "expired" if self.expires_at < timezone.now()
            else "active"
        )
        return f"{self.perk.code} for {self.user.username} ({state})"

    @property
    def is_active(self):
        return (
            self.consumed_at is None
            and self.cancelled_at is None
            and self.expires_at > timezone.now()
        )

    @property
    def is_held_by(self):
        """Return the session_key this row is currently held by, or None."""
        return self.session_key if self.is_active else None


class CustomerVoucher(models.Model):
    id                          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    value                       = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    balance                     = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=0.0)
    # 🌟 NEW FIELD: Tracks exactly how much of this row is held by an active cart.
    locked_amount               = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], default=Decimal('0.00'))
    purchaser_email             = models.EmailField()
    registered_email            = models.EmailField(null=True, blank=True)
    owner                       = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="vouchers")

    is_claimed                  = models.BooleanField(default=False)
    claimed_date                = models.DateTimeField(null=True, blank=True)
    is_used                     = models.BooleanField(default=False)
    used_date                   = models.DateTimeField(null=True, blank=True)

    created_date                = models.DateTimeField(auto_now_add=True)
    updated_date                = models.DateTimeField(auto_now=True)

    # 🌟 SECURE EXTENSION VARIANCE TRACKING FIELDS
    secure_pin                  = models.CharField(max_length=6, null=True, blank=True)
    pin_expiry                  = models.DateTimeField(null=True, blank=True)
    failed_pin_attempts         = models.PositiveSmallIntegerField(default=0)
    is_locked                   = models.BooleanField(default=False)       
    locked_by_session           = models.CharField(max_length=100, blank=True, null=True)
    locked_at                   = models.DateTimeField(blank=True, null=True)
    # Activity marker for the lock-holder. Refreshed on every lock
    # write (apply_voucher, refresh_applied_voucher_lock,
    # capture_paypal_order, place_order). A lock whose last_touched_at
    # is older than ABANDONED_LOCK_MINUTES is considered abandoned by
    # any other session and may be silently recovered. See
    # carts.views.apply_voucher's abandonment branch.
    last_touched_at             = models.DateTimeField(blank=True, null=True)

    expiry_date                 = models.DateTimeField(null=True, blank=True)

    refunded_from_order = models.ForeignKey(
        'orders.Order',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='refunded_vouchers',
        help_text="Set only when this voucher was created as a cancellation refund."
    )
    source = models.CharField(
        max_length=20,
        choices=[('PURCHASE', 'Purchase'), ('REFUND', 'Refund')],
        default='PURCHASE',
    )

    def __str__(self):
        return f"{self.purchaser_email} - CNY {self.value}"
    
    def generate_registration_link(self, request):
        return request.build_absolute_uri(reverse('claim_voucher_url', args=[str(self.id)]))
    
    # def has_available_pin_attempts(self):
    #     return self.failed_pin_attempts < 3 and not self.is_locked
    
    def claim(self, email):
        """Executes explicit structural balance transformations."""
        if self.is_claimed:
            return False
        self.is_claimed = True
        self.claimed_date = timezone.now()
        self.registered_email = email.strip().lower()
        self.save()
        return True
    
    def save(self, *args, **kwargs):
        """
        🚀 Lifespan Controller: Automatically calculates and sets a 1-year 
        expiry date for unclaimed guest vouchers when they are first generated.
        """
        if not self.pk and not self.expiry_date:
            from datetime import timedelta
            self.expiry_date = timezone.now() + timedelta(days=365)

        super().save(*args, **kwargs)

    def is_expired(self):
        """Evaluates whether the credit token has passed its legal lifespan."""
        if self.expiry_date and timezone.now() > self.expiry_date:
            return True
        return False
   

class VoucherLedger(models.Model):
    """
    Immutable audit log of every voucher balance change.

    The old history used to be reconstructed from CustomerVoucher rows +
    OrderVoucherUsage rows, which could not represent a restoration of
    balance on an existing voucher. This model makes every credit and
    debit a first-class row, so a "refund restore" is distinguishable
    from a "top-up" without any date-matching heuristics.
    """
    voucher = models.ForeignKey(
        CustomerVoucher, on_delete=models.CASCADE,
        related_name='ledger_entries',
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    balance_after = models.DecimalField(max_digits=10, decimal_places=2)
    entry_type = models.CharField(max_length=20, choices=[
        ('TOPUP', 'Top-up (purchase)'),
        ('USAGE', 'Usage (spend)'),
        ('REFUND_RESTORE', 'Refund (restore to original)'),
        ('REFUND_NEW', 'Refund (new voucher issued)'),
    ])
    reference_order = models.ForeignKey(
        'orders.Order', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='voucher_ledger_entries',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['voucher', '-created_at']),
            models.Index(fields=['reference_order']),
        ]

    
class ChatMessage(models.Model):
    sender = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='sent_messages')
    receiver = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='received_messages')
    content = models.TextField(max_length=1000)
    image = models.ImageField(upload_to='chat_images/', blank=True, null=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ['timestamp']

    def __str__(self):
        return f"{self.sender}: {self.content}"

    def save(self, *args, **kwargs):
        """
        Custom save method to handle image resizing in memory 
        before saving to storage (Local or Cloud).
        """
        if len(self.content) > 1000:
            raise ValidationError("Content cannot exceed 255 characters.")
        
        # ⇩ REMOVED the image resize block. The core pipeline handles it now.
        # if self.image:
        #     # 1. Open the image directly from the field
        #     img = Image.open(self.image)
        #     # Check if resizing is needed
        #     if img.height > 800 or img.width > 800:
        #         # 2. Resize
        #         img.thumbnail((800, 800))
        #         # 3. Prepare the buffer (RAM)
        #         buffer = io.BytesIO()
        #         # Get original format (JPEG, PNG, etc.) to maintain consistency
        #         img_format = img.format if img.format else 'JPEG'
        #         img.save(buffer, format=img_format, quality=85)
        #         # 4. Point the field to the new resized data
        #         # Use save=False here to prevent the model from saving itself again
        #         # and creating an infinite loop.
        #         filename = self.image.name
        #         self.image.save(filename, ContentFile(buffer.getvalue()), save=False)

        # 5. Call the 'real' save method to write to the database
        super().save(*args, **kwargs)


class CampaignAnnouncement(models.Model):
    """
    A re-sendable announcement email for a platform campaign (Perk).

    The artisan-supplied prose lives in `body`. The fixed layout —
    campaign name, discount, funding split, deadline, lockout notice —
    lives in the email template and is rendered from the related Perk
    on every send, so the structured details are always current even
    if the announcement body was written weeks ago.

    Re-send semantics: the admin action
    send_campaign_announcement_action dispatches to every recipient in
    `recipient_scope` on every invocation. This is the "edit and
    re-send" workflow — no per-recipient receipt tracking. See
    Backlog 44 design notes for why the receipt-table alternative was
    rejected (the action is human-driven, and accidental double-sends
    are recoverable — the cost of a receipt table exceeds the cost of
    the occasional duplicate email).

    recipient_scope:
      * ELIGIBLE_ARTISANS — verified artisans with at least one
        Published, active variation whose platform_commission_pct > 0
        and whose price >= original_price (i.e. not on artisan sale).
        This is the same gate line_participates_in_platform_perk uses,
        so the recipient set matches the artisans who actually have a
        decision to make.
      * ALL_VERIFIED_ARTISANS — every CreatorProfile with
        is_verified=True. Use for general marketing announcements
        where the artisan doesn't need to have a SKU in a specific
        campaign shape to care.

    Pairs with accounts.tasks.send_campaign_announcement_email_task
    (dispatcher) and templates/emails/campaign_announcement.html /
    .txt (renderer).
    """

    class RecipientScope(models.TextChoices):
        ELIGIBLE_ARTISANS = "ELIGIBLE_ARTISANS", "Eligible artisans"
        ALL_VERIFIED_ARTISANS = "ALL_VERIFIED_ARTISANS", "All verified artisans"

    perk = models.ForeignKey(
        'accounts.Perk',
        on_delete=models.CASCADE,
        related_name='announcements',
    )
    subject = models.CharField(max_length=200)
    body = CKEditor5Field(config_name='extends', blank=True, null=True)
    recipient_scope = models.CharField(
        max_length=30,
        choices=RecipientScope.choices,
        default=RecipientScope.ELIGIBLE_ARTISANS,
        help_text=(
            "ELIGIBLE_ARTISANS: only artisans with a commission-bearing, "
            "not-on-sale variation on a Published product. "
            "ALL_VERIFIED_ARTISANS: every verified artisan. "
            "See the class docstring for the exact predicate."
        ),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='+',
    )
    last_sent_at = models.DateTimeField(null=True, blank=True)
    send_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Campaign announcement'
        verbose_name_plural = 'Campaign announcements'

    def __str__(self):
        return f"{self.perk.code} — {self.subject}"
