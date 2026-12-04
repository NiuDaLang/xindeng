# accounts/evaluators.py
from .models import UserPerk, PerkUsage
from datetime import timedelta, date
from django.utils import timezone
from django.db.models import Q
from core.policies import BIRTHDAY_WINDOW_DAYS, PERK_ANNIVERSARY_WINDOW_DAYS


class PerkEvaluator:
    @staticmethod
    def get_eligibility_status(user, perk, session_key=None):
        """
        Return an eligibility status string for (user, perk).

        Order of checks — do not reorder without re-reading the
        reasoning below:

          1. Perk-level exhaust check (OUT_OF_STOCK).
          2. Guest gate: unauthenticated users are denied member-only
             perks (REQUIRES_AUTHENTICATION).  This is checked BEFORE
             the general VALID return, because an out-of-stock member
             perk should still tell a guest to log in, not to stop
             trying.
          3. Perk validity window (EXPIRED).
          4. Auth-only lifecycle checks, in this order:
             already-used, then type-specific (NEW_MEMBER, BIRTHDAY,
             MAIL_ONLY, FEMALE_ONLY).

        The guest gate used to be duplicated three times in this
        function (once at the top, twice redundantly below the
        has_available_uses/validity checks).  The duplicate below the
        validity check was dead code: the top gate returns first for
        any unauthenticated user.  Consolidated to one gate.
        """
        # 1. Perk-level exhaust check. Applies to guests and members
        #    alike — if a code is fully used, no one can use it.
        if not perk.has_available_uses():
            return "OUT_OF_STOCK"

        # 2. Guest gate. Unauthenticated shoppers cannot use
        #    member-only codes. is_member_exclusive is the explicit
        #    signal; the token check catches legacy codes that were
        #    created before the flag existed.
        is_guest = not user or not user.is_authenticated
        if is_guest:
            code_upper = perk.code.upper()
            if (
                perk.is_member_exclusive
                or any(tok in code_upper for tok in ("NEW_MEMBER", "BIRTHDAY", "FEMALE_ONLY", "MAIL_ONLY", "VIP"))
            ):
                return "REQUIRES_AUTHENTICATION"
            # A public code is fine for guests — return without
            # touching user.profile or UserPerk.
            return "VALID"

        # 3. Perk validity window. At this point the user is
        #    authenticated; the window check is user-independent, so
        #    it can run for everyone from here down.
        if not perk.is_active or not perk.is_within_validity_period():
            return "EXPIRED"

        # 3b. Reservation check. A PerkUsage row held by a different
        #     session for the same (user, perk) blocks a second claim.
        #     Case 2 of the reservation model — concurrent checkouts
        #     in two tabs. If session_key is None (caller not updated),
        #     skip the check to preserve legacy behaviour.
        if session_key:
            active_reservation = (
                PerkUsage.objects
                .filter(
                    user=user,
                    perk=perk,
                    consumed_at__isnull=True,
                    cancelled_at__isnull=True,
                    expires_at__gt=timezone.now(),
                )
                .exclude(session_key=session_key)
                .exists()
            )
            if active_reservation:
                return "RESERVED_BY_OTHER"

        # 4. Already-used check (auth only).
        if UserPerk.objects.filter(
            Q(is_used=True) | Q(used_at__isnull=False),
            user=user,
            perk=perk,
        ).exists():
            return "ALREADY_USED"

        code = perk.code.upper()

        # (1) New Member — first 30 days from signup.
        if "NEW_MEMBER" in code:
            thirty_days_ago = timezone.now() - timedelta(days=30)
            if user.date_joined < thirty_days_ago:
                return "NEW_MEMBER_PERK_EXPIRED"

        # (2) Birthday — two-sided window [bday - N, bday + N].
        #     The old code used a one-sided [bday, bday + 14] window,
        #     which made the perk unusable for anyone whose birthday
        #     had already passed this year but who had not yet used
        #     it. The window is now symmetric and constant-driven;
        #     BIRTHDAY_WINDOW_DAYS is the single source of truth.
        if "BIRTHDAY" in code:
            profile = getattr(user, "profile", None)
            if not profile or not profile.dob:
                return "NO_DOB_DATA"
            today = date.today()
            try:
                this_year_bday = profile.dob.replace(year=today.year)
            except ValueError:
                # Feb 29 on a non-leap year — target Feb 28 instead.
                this_year_bday = profile.dob.replace(year=today.year, day=28)
            window_start = this_year_bday - timedelta(days=BIRTHDAY_WINDOW_DAYS)
            window_end = this_year_bday + timedelta(days=BIRTHDAY_WINDOW_DAYS)
            if not (window_start <= today <= window_end):
                return "THIS_BIRTHDAY_PERK_EXPIRED"

        # (3) Mail-only anniversary — two-sided window around the
        #     user's date_joined anniversary. Same shape as the
        #     birthday window, keyed off signup rather than birth.
        if "MAIL_ONLY" in code:
            today = date.today()
            joined = user.date_joined.date() if hasattr(user.date_joined, "date") else user.date_joined
            try:
                anniversary = joined.replace(year=today.year)
            except ValueError:
                anniversary = joined.replace(year=today.year, day=28)
            window_start = anniversary - timedelta(days=PERK_ANNIVERSARY_WINDOW_DAYS)
            window_end = anniversary + timedelta(days=PERK_ANNIVERSARY_WINDOW_DAYS)
            if not (window_start <= today <= window_end):
                return "THIS_ANNIVERSARY_PERK_EXPIRED"

        # (4) Female-only — current gender must be FEMALE.
        #     The gender-change lockout (three strikes) is deferred
        #     to Commit 4b because it requires a schema field on
        #     UserProfile that does not exist yet. This branch only
        #     enforces the current-value check.
        if "FEMALE_ONLY" in code:
            profile = getattr(user, "profile", None)
            if not profile:
                return "NO_PROFILE_DATA"
            # Gender-change lockout (P-3): three changes permanently
            # lock the FEMALE_ONLY perk for this user. The counter
            # increments on every real change in UserProfile.save();
            # reading it here closes the "flip repeatedly for the
            # perk" loophole without any admin-side rate limit.
            if (profile.gender_changes or 0) >= 3:
                return "GENDER_CHANGE_LOCKOUT"
            if profile.gender != "FEMALE":
                return "FEMALE_ONLY"

        return "VALID"