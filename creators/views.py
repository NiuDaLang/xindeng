# creators/views.py
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Address, Account, Perk
from store.models import (
    Product, ProductGallery, ProductVariation, ProductReviewLog,
    ArtisanVaultUpload, ProductVariationGallery, VariationCampaignEnrolment
)
from orders.models import OrderProduct, TrackingNumber

from .context import artisan_dashboard_context
from taggit.models import Tag

from .decorators import artisan_required
from .models import CreatorProfile, CraftType, ArtisanChatMessage, ArtisanAdminMessage
# If you go with Approach A:
from django.conf import settings
import os
from blog.models import Post, BlogPostReviewLog
from django.db.models import Q, Prefetch, Max, Count, Sum
from django.core.paginator import Paginator
from accounts.data import DESTINATIONS_MAINLAND_CHINA

from .utils import get_search_variants
from django.template import TemplateDoesNotExist
from django.template.loader import get_template
from .utils import stable_shuffle_queryset
import hashlib
from pathlib import Path
import uuid
import random
from datetime import datetime
from .forms import (
    ArtisanApplicationForm, 
    CreatorProfileForm, 
    BlogPostForm, 
    ArtisanVaultUploadForm
)
from orders.models import OrderProduct, TrackingNumber

from django.http import FileResponse, HttpResponse
from django.urls import reverse
from blog.tasks import send_blog_submission_email_task
from settlements.models import ArtisanSettlementLine

from store.forms import ArtisanProductForm, ProductVariationForm
from category.models import Category
from django_ckeditor_5.widgets import CKEditor5Widget
from django.http import JsonResponse
from django.http import Http404
import json
from django.core.exceptions import ValidationError

from store.tasks import (
    send_product_submission_email_task,
    send_product_deactivation_request_email_task,
    send_vault_upload_pending_email_task
)
import logging
logger = logging.getLogger(__name__)


PRODUCTS_PREVIEW_LIMIT = 8

# ═══════════════════════════════════════════════════════════════════════════
# PUBLIC VIEWS — 匠人 Public-Facing Pages
# ═══════════════════════════════════════════════════════════════════════════

# def artisan_landing(request):
#     """
#     Hub page for 匠人 (Artisans). Hero with monthly atelier window,
#     featured artisans preview, recent works, join CTA.
#     """

#     # ── Featured artisans ─────────────────────────────────
#     featured_artisans = (
#         CreatorProfile.objects
#         .filter(is_verified=True)
#         .order_by('-is_premium', '-created_at')[:6]
#     )

#     # ── Featured products (recent artisan works) ──────────
#     featured_products = (
#         Product.objects
#         .filter(is_active=True, creator__is_verified=True)
#         .select_related('creator', 'category')
#         .order_by('-created_date')[:8]
#     )

#     # ── Monthly atelier clip ──────────────────────────────
#     current_month = timezone.now().month

#     monthly_clips = {
#         1:  {'file': 'atelier_january_calligraphy.mp4',  'title_en': 'Ink & Brush',     'title_cn': '揮毫迎歲'},
#         2:  {'file': 'atelier_february_embroidery.mp4',  'title_en': 'Silk & Thread',    'title_cn': '春絲如詩'},
#         3:  {'file': 'atelier_march_ceramics.mp4',       'title_en': 'Clay & Wheel',     'title_cn': '陶韻初醒'},
#         4:  {'file': 'atelier_april_bamboo.mp4',         'title_en': 'Bamboo & Knife',   'title_cn': '竹影清風'},
#         5:  {'file': 'atelier_may_inkwash.mp4',          'title_en': 'Ink Wash',         'title_cn': '墨染山河'},
#         6:  {'file': 'atelier_june_woodwork.mp4',        'title_en': 'Wood & Loom',      'title_cn': '機杼聲中'},
#         7:  {'file': 'atelier_july_jade.mp4',            'title_en': 'Jade & Stone',     'title_cn': '玉石細語'},
#         8:  {'file': 'atelier_august_lacquer.mp4',       'title_en': 'Lacquer',          'title_cn': '漆藝流光'},
#         9:  {'file': 'atelier_september_papercut.mp4',   'title_en': 'Paper & Cut',      'title_cn': '剪紙成詩'},
#         10: {'file': 'atelier_october_silver.mp4',       'title_en': 'Silver & Hammer',  'title_cn': '銀匠心事'},
#         11: {'file': 'atelier_november_teapot.mp4',      'title_en': 'Tea & Pot',        'title_cn': '茶香器韻'},
#         12: {'file': 'atelier_december_kiln.mp4',        'title_en': 'Fire & Glaze',     'title_cn': '窯火冬祭'},
#     }

#     current_clip = monthly_clips.get(current_month, {
#         'file': 'artisans_sample_clip.mp4',
#         'title_en': 'Atelier',
#         'title_cn': '匠人工坊',
#     })

#     # Build the media URL — fall back to sample if the specific month's file doesn't exist yet

#     monthly_file_path = os.path.join(
#         settings.MEDIA_ROOT,
#         'artisans', 'hero', current_clip['file']
#     )

#     if not os.path.exists(monthly_file_path):
#         # Fallback to the sample clip until the monthly assets are ready
#         current_clip = {
#             'file': 'artisans_sample_clip.mp4',
#             'title_en': 'Atelier',
#             'title_cn': '匠人工坊',
#         }

#     current_clip['video_url'] = f"{settings.MEDIA_URL}artisans/hero/{current_clip['file']}"

#     # 🌟 Recent artisan-authored blog posts
#     recent_artisan_posts = (
#         Post.objects
#         .filter(
#             status='Published',
#             creator__isnull=False,
#             creator__is_verified=True,
#         )
#         .select_related('creator')
#         .order_by('-created_at')[:3]
#     )

#     context = {
#         'featured_artisans': featured_artisans,
#         'featured_products': featured_products,
#         'recent_artisan_posts': recent_artisan_posts, 
#         'current_clip': current_clip,
#         'page_title': 'Artisans｜匠人',
#         'main_title': 'Soul of Craft｜匠心之魂',
#         'sub_title_1': 'Where Timeless Art Meets Modern Life｜古老手藝，當代心燈',
#     }
#     return render(request, 'artisans/artisan_landing.html', context)


def artisan_landing(request):
    """
    Hub page for 匠人 (Artisans). Hero with monthly atelier window,
    featured artisans preview, recent works, join CTA.
    """
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static

    # ── Featured artisans ─────────────────────────────────
    featured_artisans = (
        CreatorProfile.objects
        .filter(is_verified=True)
        .order_by('-is_premium', '-created_at')[:6]
    )

    # ── Featured products (recent artisan works) ──────────
    featured_products = (
        Product.objects
        .filter(is_active=True, creator__is_verified=True)
        .select_related('creator', 'category')
        .order_by('-created_date')[:8]
    )

    # ── Monthly atelier clip ──────────────────────────────
    current_month = timezone.now().month

    monthly_clips = {
        1:  {'file': 'atelier_january_calligraphy.mp4',  'title_en': 'Ink & Brush',     'title_cn': '揮毫迎歲'},
        # ... (unchanged)
        12: {'file': 'atelier_december_kiln.mp4',        'title_en': 'Fire & Glaze',     'title_cn': '窯火冬祭'},
    }

    FALLBACK_CLIP = {
        'file': 'artisans_sample_clip.mp4',
        'title_en': 'Atelier',
        'title_cn': '匠人工坊',
    }

    current_clip = dict(monthly_clips.get(current_month, FALLBACK_CLIP))

    # If the specific month's clip doesn't exist yet, fall back to the sample.
    # finders.find() checks all STATICFILES_DIRS, not MEDIA_ROOT.
    if not finders.find(f"artisans/hero/{current_clip['file']}"):
        current_clip = dict(FALLBACK_CLIP)

    # ── Recent artisan-authored blog posts ────────────────
    recent_artisan_posts = (
        Post.objects
        .filter(
            status='Published',
            creator__isnull=False,
            creator__is_verified=True,
        )
        .select_related('creator')
        .order_by('-created_at')[:3]
    )

    context = {
        'featured_artisans': featured_artisans,
        'featured_products': featured_products,
        'recent_artisan_posts': recent_artisan_posts,
        'current_clip': current_clip,
        'current_clip_url': static(f"artisans/hero/{current_clip['file']}"),
        'page_title': 'Artisans｜匠人',
        'main_title': 'Soul of Craft｜匠心之魂',
        'sub_title_1': 'Where Timeless Art Meets Modern Life｜古老手藝，當代心燈',
    }
    return render(request, 'artisans/artisan_landing.html', context)


def artisan_list(request):
    """
    Profiles page (匠心). Grid of artisan cards with search + craft + province filters.
    HTMX-enabled filters that swap only the grid.
    """
    qs = CreatorProfile.objects.filter(is_verified=True)

    # ── SEARCH ────────────────────────────────────────
    q = request.GET.get('q', '').strip()
    if q:
        variants = get_search_variants(q)
        # Build an OR query that matches any variant
        variant_q = Q()
        for v in variants:
            variant_q |= (
                Q(display_name__icontains=v) |
                Q(tagline__icontains=v) |
                Q(bio__icontains=v) |
                Q(province__icontains=v) |
                Q(city__icontains=v) |
                Q(craft_types__name__icontains=v) | 
                Q(craft_types__label__icontains=v) |
                Q(tags__name__icontains=v)
            )
        qs = qs.filter(variant_q).distinct()

    # ── CRAFT FILTER ──────────────────────────────────
    craft = request.GET.get('craft', '').strip()
    if craft:
        qs = qs.filter(craft_types__name=craft).distinct()

    # ── PROVINCE FILTER ───────────────────────────────
    province = request.GET.get('province', '').strip()
    if province:
        qs = qs.filter(province=province)

    # Premium first, then alphabetical within tier
    qs = qs.order_by('-is_premium', 'display_name')

    paginator = Paginator(qs, 24)
    page_obj = paginator.get_page(request.GET.get('page'))

    # Distinct provinces for the province dropdown — only from verified artisans
    provinces = (
        CreatorProfile.objects
        .filter(is_verified=True)
        .exclude(province='')
        .values_list('province', flat=True)
        .distinct()
        .order_by('province')
    )

    # Map province keys to bilingual display labels
    province_labels = dict(DESTINATIONS_MAINLAND_CHINA)
    current_province_label = province_labels.get(province, province) if province else ''

    context = {
        'page_obj': page_obj,
        'artisans': page_obj,
        'craft_choices': CraftType.objects.all(),
        'provinces': provinces,
        'province_labels': province_labels,
        'current_province_label': current_province_label,
        'current_q': q,
        'current_craft': craft,
        'current_province': province,
        'page_title': 'Artisan Profiles｜匠心',
        'main_title': 'Artisan Profiles｜匠心',
        'sub_title_1': 'Each heart, a story. Each hand, a signature.',
        'sub_title_2': '每一顆匠心，都是一則故事；每一雙手，都有獨特的印記。',
        'bread_crumb_1': 'Home｜首頁',
        'bread_crumb_2': 'Artisans｜匠人',
        'bread_crumb_3': 'Profiles｜匠心',
        'bread_crumb_1_url': '/',
        'bread_crumb_2_url': '/artisans/',
        'bread_crumb_3_url': '/artisans/profiles/',
    }

    # HTMX intercept — return only the grid partial
    if request.headers.get('HX-Request'):
        return render(request, 'artisans/partials/_artisan_filter_region.html', context)

    return render(request, 'artisans/artisan_list.html', context)


def resolve_artisan_template(artisan):
    """
    Returns the template path for the artisan's public page.
    Priority:
    1. Custom premium template (D) if published and file exists
    2. Standard layout A/B/C based on page_template
    3. Fall back to C if the specific file is missing or invalid
    """
    # Premium custom path
    if (
        artisan.is_premium
        and artisan.page_template == 'D'
        and artisan.premium_page_published
    ):
        premium_path = f'artisans/premium/{artisan.pk}_premium_page.html'
        try:
            get_template(premium_path)  # Raises TemplateDoesNotExist if missing
            return premium_path
        except TemplateDoesNotExist:
            # Custom file missing — log a warning, fall back to standard
            import logging
            logger = logging.getLogger(__name__)
            logger.warning(
                f"Premium template missing for CreatorProfile pk={artisan.pk} "
                f"({artisan.display_name}). Falling back to layout C."
            )
            # fall through to standard dispatch

    # Standard layout
    template_map = {
        'A': 'artisans/detail/artisan_detail_a.html',
        'B': 'artisans/detail/artisan_detail_b.html',
        'C': 'artisans/detail/artisan_detail_c.html',
    }
    return template_map.get(
        artisan.page_template,
        'artisans/detail/artisan_detail_c.html'  # safe default
    )


def artisan_detail(request, slug):
    artisan = get_object_or_404(CreatorProfile, slug=slug, is_verified=True)

    all_products = (
        artisan.products
        .filter(is_active=True)
        .select_related('category')
        .order_by('-created_date')
    )
    product_count = all_products.count()
    products = all_products[:PRODUCTS_PREVIEW_LIMIT]

    blog_posts = (
        Post.objects
        .filter(creator=artisan, status='Published')
        .order_by('-created_at')[:3]
    )

    gallery_items = (
        ProductGallery.objects
        .filter(
            product__creator=artisan,
            product__is_active=True,
            is_featured_in_gallery=True,
        )
        .select_related('product')
        .order_by('-gallery_order', '?')[:12]
    )

    other_artisans = (
        CreatorProfile.objects
        .filter(is_verified=True)
        .exclude(pk=artisan.pk)
        .order_by('-is_premium', '-created_at')[:4]
    )

    template_name = resolve_artisan_template(artisan)

    context = {
        'artisan': artisan,
        'products': products,
        'product_count': product_count,
        'has_more_products': product_count > PRODUCTS_PREVIEW_LIMIT,
        'blog_posts': blog_posts,
        'gallery_items': gallery_items,
        'other_artisans': other_artisans,
        'page_title': f'{artisan.display_name}｜匠人',
    }
    return render(request, template_name, context)


def _pick_one_image_per_product(queryset, seed_extra=''):
    """
    Given a queryset of ProductGallery items, returns a Python list with
    ONE item per product (randomly chosen), shuffled deterministically for
    the current day. Rotates at midnight.
    """
    today = timezone.now().strftime('%Y%m%d')
    seed_str = f"{today}:{seed_extra}"
    seed = int(hashlib.md5(seed_str.encode()).hexdigest(), 16) % (2**32)
    rnd = random.Random(seed)

    # Group items by product
    by_product = {}
    for item in queryset:
        by_product.setdefault(item.product_id, []).append(item)

    # Pick one per product
    chosen = [rnd.choice(items) for items in by_product.values()]

    # Shuffle the final order
    rnd.shuffle(chosen)
    return chosen


def artisan_gallery(request):
    qs = (
        ProductGallery.objects
        .filter(
            is_featured_in_gallery=True,
            product__is_active=True,
            product__creator__isnull=False,
            product__creator__is_verified=True,
        )
        .select_related('product', 'product__creator')
    )

    craft = request.GET.get('craft', '').strip()
    if craft:
        # qs = qs.filter(product__creator__craft_types__name=craft).distinct()
        qs = qs.filter(
            Q(product__craft_types__name=craft) |
            Q(product__craft_types__isnull=True, product__creator__craft_types__name=craft)
        ).distinct()

    # 🌟 One image per product, rotated daily
    images = _pick_one_image_per_product(qs, seed_extra='artisan-gallery')[:60]

    context = {
        'images': images,
        'image_count': len(images),
        'craft_choices': CraftType.objects.all(),
        'current_craft': craft,
        'page_title': 'Gallery｜匠作',
        'main_title': 'Gallery｜匠作',
        'sub_title_1': 'A visual stroll through the artisan market.',
        'sub_title_2': '漫步於匠人的市集之間。',
        'bread_crumb_1': 'Home｜首頁',
        'bread_crumb_2': 'Artisans｜匠人',
        'bread_crumb_3': 'Gallery｜匠作',
        'bread_crumb_1_url': '/',
        'bread_crumb_2_url': '/artisans/',
        'bread_crumb_3_url': '/artisans/gallery/',
    }

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/partials/_gallery_region.html', context)

    return render(request, 'artisans/artisan_gallery.html', context)


def artisan_blog_list(request):
    """
    Hub for browsing all artisan-authored blog posts.
    Search + optional craft filter, chronological feed.
    """

    qs = (
        Post.objects
        .filter(
            status='Published',
            creator__isnull=False,
            creator__is_verified=True,
        )
        .select_related('creator')
        .order_by('-created_at')
    )
    # ── SEARCH ─────────────────────────────────────────
    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(
            Q(title__icontains=q) |
            Q(short_description__icontains=q) |
            Q(blog_body__icontains=q) |
            Q(creator__display_name__icontains=q) |
            Q(creator__tagline__icontains=q) |
            Q(creator__bio__icontains=q) |
            Q(creator__province__icontains=q) |
            Q(creator__city__icontains=q) |
            Q(creator__craft_types__name__icontains=q) |
            Q(creator__craft_types__label__icontains=q) |
            Q(tags__name__icontains=q)
        ).distinct()

    # ── OPTIONAL CRAFT FILTER ──────────────────────────
    craft = request.GET.get('craft', '').strip()
    if craft:
        qs = qs.filter(creator__craft_types__name=craft).distinct()

    # ── ARTISAN FILTER ──────────────────────────
    artisan_slug = request.GET.get('artisan', '').strip()
    if artisan_slug:
        qs = qs.filter(creator__slug=artisan_slug)

    paginator = Paginator(qs, 12)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'page_obj': page_obj,
        'posts': page_obj,
        'craft_choices': CraftType.objects.all(),
        'current_q': q,
        'current_craft': craft,
        'page_title': 'Artisan Notes｜匠人筆記',
        'main_title': 'Artisan Notes｜匠人筆記',
        'sub_title_1': 'Stories, reflections, and process notes from the atelier.',
        'sub_title_2': '來自工坊的故事、思緒與創作歷程。',
        'bread_crumb_1': 'Home｜首頁',
        'bread_crumb_2': 'Artisans｜匠人',
        'bread_crumb_3': 'Notes｜筆記',
        'bread_crumb_1_url': '/',
        'bread_crumb_2_url': '/artisans/',
        'bread_crumb_3_url': '/artisans/blogs/',
    }

    # HTMX intercept — return only the grid partial
    if request.headers.get('HX-Request'):
        return render(request, 'artisans/partials/_artisan_notes_region.html', context)
    
    return render(request, 'artisans/artisan_blog_list.html', context)


def artisan_join(request):
    """
    Public join page: pitch + application form.
    Generates a math puzzle and stores the expected answer in the session.
    """
    if request.method == 'POST':
        form = ArtisanApplicationForm(request.POST)
        if form.is_valid():
            # ── Anti-bot checks ──
            # 1. Time check
            timestamp_str = form.cleaned_data.get('render_timestamp', '')
            if timestamp_str:
                try:
                    rendered_at = datetime.fromisoformat(timestamp_str)
                    elapsed = (timezone.now() - rendered_at).total_seconds()
                    if elapsed < 3:
                        form.add_error(None, "Submission too fast. Please try again.")
                        return _render_join_with_new_math(request, form)
                except (ValueError, TypeError):
                    pass

            # 2. Math check
            expected = request.session.get('join_math_answer')
            given = form.cleaned_data.get('math_answer')
            if expected is None or str(given) != str(expected):
                form.add_error('math_answer', "走神了？再算一遍～")
                return _render_join_with_new_math(request, form)

            # 3. Store the cleaned data in session and redirect to a PDF-gen endpoint
            request.session['pending_application'] = {
                'display_name': form.cleaned_data['display_name'],
                'full_name': form.cleaned_data['full_name'],
                'email': form.cleaned_data['email'],
                'phone': form.cleaned_data.get('phone', ''),
                'wechat': form.cleaned_data.get('wechat', ''),
                'province': form.cleaned_data['province'],
                'city': form.cleaned_data.get('city', ''),
                'craft_types': [ct.label for ct in form.cleaned_data['craft_types']],
                'portfolio_url': form.cleaned_data.get('portfolio_url', ''),
                'short_bio': form.cleaned_data['short_bio'],
                'reason_for_joining': form.cleaned_data['reason_for_joining'],
                'submitted_at': timezone.now().strftime('%Y-%m-%d %H:%M'),
            }
            request.session.modified = True
            return redirect('artisan_join_success')

        # Invalid — regenerate math and re-render
        return _render_join_with_new_math(request, form)

    # GET — render fresh form with new math
    form = ArtisanApplicationForm()
    return _render_join_with_new_math(request, form)


def _render_join_with_new_math(request, form):
    """Helper: generates a new math challenge, stores answer in session, renders the page."""
    a = random.randint(3, 12)
    b = random.randint(2, 9)
    request.session['join_math_answer'] = str(a + b)
    request.session['join_math_prompt'] = f"What is {a} + {b}?"
    request.session.modified = True

    context = {
        'form': form,
        'math_prompt': request.session['join_math_prompt'],
        'page_title': 'Join as Artisan｜同匠',
        'main_title': 'Become an Artisan｜成為匠人',
        'sub_title_1': 'If your hands shape things with care, we would love to hear from you.',
        'sub_title_2': '若您以匠心親手造物，我們誠摯期待您的加入。',
    }
    return render(request, 'artisans/artisan_join.html', context)


def artisan_join_success(request):
    pending = request.session.get('pending_application')
    if not pending:
        return redirect('artisan_join')

    recipient_email = 'hello@yourdomain.com'   # ← REPLACE with your real address
    subject = f"匠人申請 — {pending['display_name']}"

    plain_body = (
        f"您好，\n\n"
        f"我是 {pending['display_name']}（{pending['full_name']}），"
        f"來自 {pending['province']}"
        f"{' ' + pending['city'] if pending.get('city') else ''}，"
        f"專注於 {', '.join(pending['craft_types'])}。\n\n"
        f"我的申請文件已附於此郵件。\n\n"
        f"聯絡方式：\n"
        f"電郵：{pending['email']}\n"
    )
    if pending.get('phone'):
        plain_body += f"電話：{pending['phone']}\n"
    if pending.get('wechat'):
        plain_body += f"微信：{pending['wechat']}\n"
    plain_body += "\n謝謝！\n"

    from urllib.parse import quote
    mailto_url = f"mailto:{recipient_email}?subject={quote(subject)}&body={quote(plain_body)}"

    context = {
        'pending': pending,
        'mailto_url': mailto_url,
        'recipient_email': recipient_email,
        'subject': subject,
        'plain_body': plain_body,
        'page_title': 'Application Ready｜申請已備妥',
    }
    return render(request, 'artisans/artisan_join_success.html', context)


def artisan_join_pdf(request):
    """
    Generate the application PDF from the session-stored data and serve as a download.
    """
    pending = request.session.get('pending_application')
    if not pending:
        return redirect('artisan_join')

    from .utils import generate_application_pdf
    pdf_buffer = generate_application_pdf(pending)

    return FileResponse(
        pdf_buffer,
        as_attachment=True,
        filename=f"application_{pending['display_name']}.pdf",
        content_type='application/pdf',
    )


# ═══════════════════════════════════════════════════════════════════════════
# ROLE SWITCH — Dual-role login flow
# ═══════════════════════════════════════════════════════════════════════════

@login_required
def role_select(request):
    """
    If a verified artisan logs in, this page asks: 'Buyer or Creator?'
    Non-artisans get silently redirected to the standard dashboard.
    """
    profile = getattr(request.user, 'creator_profile', None)
    if not profile or not profile.is_verified:
        return redirect('dashboard')  # your existing member dashboard URL name
    return render(request, 'artisans/role_select.html', {
        'profile': profile,
        'page_title': 'Choose View｜選擇模式',
    })


@login_required
def set_role(request, role):
    """
    Session-based role switch. Sets active_role then redirects to correct dashboard.
    """
    if role not in ('buyer', 'creator'):
        return redirect('home')

    if role == 'creator':
        profile = getattr(request.user, 'creator_profile', None)
        if not profile or not profile.is_verified:
            return redirect('dashboard', subpage="main")
        request.session['active_role'] = 'creator'
        return redirect('a_dashboard')

    request.session['active_role'] = 'buyer'
    return redirect('dashboard', subpage="main")  # your member dashboard URL name


# ═══════════════════════════════════════════════════════════════════════════
# ARTISAN DASHBOARD — 匠人工作台
# ═══════════════════════════════════════════════════════════════════════════

@artisan_required
def dashboard_overview(request):
    profile = request.user.creator_profile

    pending_lines = OrderProduct.objects.filter(
        fulfilled_by=profile,
        is_dispatched=False,
    ).select_related('order', 'product', 'product_variation').order_by('-order__created_at')

    dispatched_this_week = OrderProduct.objects.filter(
        fulfilled_by=profile,
        is_dispatched=True,
        dispatched_at__gte=timezone.now() - timedelta(days=7),
    ).count()

    total_products = profile.products.filter(is_active=True).count()
    recent_posts = profile.posts.filter(status='Published').order_by('-created_at')[:3]

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'overview',
        'dispatched_this_week': dispatched_this_week,
        'total_products': total_products,
        'pending_lines_preview': pending_lines[:5],
        'recent_posts': recent_posts,
        'page_title': 'Overview｜匠人工作台',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_overview_panel.html', context)
    return render(request, 'artisans/dashboard/overview.html', context)


@artisan_required
def dashboard_orders(request):
    profile = request.user.creator_profile

    base_qs = OrderProduct.objects.filter(
        fulfilled_by=profile,
    ).select_related(
        'order', 'product', 'product_variation',
    ).prefetch_related(
        Prefetch('tracking_assignments', queryset=TrackingNumber.objects.all())
    ).order_by('-order__created_at')

    # Pending lines are bucketed by product type. The artisan has a
    # distinct action (or no action) per bucket:
    #
    #   pending_physical        — enter a tracking number to dispatch
    #   pending_custom_digital  — produce and upload the file for
    #                             admin review (via the product edit
    #                             page's vault-upload modal)
    #
    # INSTANT digital and voucher lines auto-fulfil at payment time and
    # are deliberately excluded. They stay in the queryset only if a
    # historical row predates the auto-fulfil flip; excluding them
    # here means a stale line can't block the artisan's view.
    pending_qs = base_qs.filter(is_dispatched=False)
    pending_physical = pending_qs.filter(product__is_physical=True)
    pending_custom_digital = pending_qs.filter(
        product__is_digital=True,
        product__digital_fulfillment_type="CUSTOM",
    )

    dispatched_lines = base_qs.filter(is_dispatched=True).exclude(order__order_status='Delivered')[:20]
    delivered_lines = (
        base_qs
        .filter(order__order_status='Delivered')
        .order_by('-dispatched_at', '-order__updated_at')[:20]
    )
    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'orders',
        'pending_physical': pending_physical,
        'pending_custom_digital': pending_custom_digital,
        'dispatched_lines': dispatched_lines,
        'delivered_lines': delivered_lines,
        'page_title': 'Orders｜訂單',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_orders_panel.html', context)
    return render(request, 'artisans/dashboard/orders.html', context)


@artisan_required
@require_POST
def dashboard_dispatch_line(request, line_id):
    profile = request.user.creator_profile
    line = get_object_or_404(
        OrderProduct, id=line_id, fulfilled_by=profile, is_dispatched=False,
    )

    if not line.product.is_physical:
        messages.error(request, "Only physical items can be dispatched.｜只有實體商品可標記發貨。")
        return dashboard_orders(request)

    dispatch_mode = request.POST.get("dispatch_mode", "").strip()
    tracking_code = request.POST.get("tracking_code", "").strip()
    carrier = request.POST.get("carrier", "").strip()

    allowed_modes = {OrderProduct.DispatchMode.VIA_PLATFORM_HUB}
    from core.settings_helpers import is_artisan_direct_ship_allowed
    if is_artisan_direct_ship_allowed():
        allowed_modes.add(OrderProduct.DispatchMode.DIRECT_TO_CUSTOMER)

    if dispatch_mode not in allowed_modes:
        messages.error(
            request,
            "Please choose how you are dispatching this parcel.｜請選擇發貨方式。",
        )
        return dashboard_orders(request)

    if not tracking_code:
        messages.error(request, "Tracking number is required.｜請填寫物流單號。")
        return dashboard_orders(request)

    with transaction.atomic():
        line.dispatch_mode = dispatch_mode
        line.dispatch_mode_chosen_at = timezone.now()
        line.is_dispatched = True
        line.dispatched_at = timezone.now()
        line.save(update_fields=[
            'dispatch_mode', 'dispatch_mode_chosen_at',
            'is_dispatched', 'dispatched_at',
        ])

        TrackingNumber.objects.create(
            order=line.order,
            order_product=line,
            tracking_code=tracking_code,
            carrier_name=carrier,
        )

    messages.success(request, "Line dispatched successfully.｜已標記發貨。")
    return dashboard_orders(request)


@artisan_required
@require_POST
def dashboard_variation_unenrol_campaign(request, product_pk, variation_pk, enrolment_pk):
    profile = request.user.creator_profile

    variation = get_object_or_404(
        ProductVariation, pk=variation_pk, product__creator=profile,
    )
    enrolment = get_object_or_404(
        VariationCampaignEnrolment, pk=enrolment_pk, variation=variation,
    )

    perk = enrolment.perk

    # 🚨 LOCKOUT GUARD: Prevent leaving if the campaign has started
    if timezone.now() >= perk.valid_from:
        messages.error(
            request,
            f"活動 {perk.code} 已經開始，無法直接退出。請聯繫平台團隊申請退出。"
            f"｜Campaign {perk.code} has already started. To unenrol, please contact the platform team.",
        )
        if request.headers.get("HX-Target") == "campaign-modal-content":
            return dashboard_product_campaigns(request, product_pk=variation.product.id)
        variations = variation.product.variations.all().order_by("created_date")
        return render(request, "artisans/dashboard/partials/_product_variation_cards.html", {
            "product": variation.product,
            "variations": variations,
        })

    perk_code = perk.code
    enrolment.delete()

    messages.success(
        request,
        f"Left campaign {perk_code}.｜已退出活動 {perk_code}。",
    )

    if request.headers.get("HX-Target") == "campaign-modal-content":
        return dashboard_product_campaigns(request, product_pk=variation.product.id)

    variations = variation.product.variations.all().order_by("created_date")
    return render(request, "artisans/dashboard/partials/_product_variation_cards.html", {
        "product": variation.product,
        "variations": variations,
    })


@artisan_required
def dashboard_product_campaigns(request, product_pk):
    """
    Render the campaign modal body for a single Published product.

    Lists every active platform campaign the artisan's variations could
    participate in, with a per-variation row for OPT_IN_BY_ARTISAN
    campaigns (the only mode with an action for the artisan to take).

    NONE and ENFORCED campaigns are rendered read-only. The modal is
    "here's what's running on your products", not strictly a to-do
    list — the artisan still benefits from seeing that a public code
    is live, even though there's nothing to click.

    Gated on Published only. A Draft product can't enrol (the campaign
    wouldn't apply to it — the SKU isn't on sale), a Pending product
    is under admin review and should not be mutating campaign state,
    and a Rejected/Unpublished product is off-sale for the same
    reason. Stock-edit uses the same gate; the two are conceptually
    paired ("actions you can take on a live product").

    The variation-partition logic mirrors line_participates_in_platform_perk
    so the artisan sees exactly what the checkout will apply. Two
    non-participating cases are surfaced per-row:
      * "on artisan sale" — original_price > price
      * "zero commission" — platform_commission_pct <= 0
    The artisan's own action (enrol/un-enrol) is available only on
    rows that clear both gates.
    """
    profile = request.user.creator_profile
    product = get_object_or_404(
        Product, pk=product_pk, creator=profile, is_deleted=False,
    )

    if product.status != "Published":
        messages.error(
            request,
            "只有已發布的作品可以管理活動報名。"
            "｜Only published products can manage campaign enrolments.",
        )
        return redirect("a_dashboard_products")

    now = timezone.now()

    # All currently-relevant campaigns. A campaign is relevant if it is
    # active, has not yet expired, and hasn't passed its enrolment deadline.
    # We deliberately do NOT filter on valid_from here: an artisan must be
    # able to opt in *before* the campaign starts. The template handles
    # the visual state of "already started" vs "upcoming".
    campaigns = list(
        Perk.objects
        .filter(is_active=True)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=now))
        .order_by("-valid_from")
        .prefetch_related(
            Prefetch(
                "variation_enrolments",
                queryset=VariationCampaignEnrolment.objects.select_related(
                    "variation__product",
                ),
                to_attr="prefetched_enrolments",
            ),
        )
    )

    variations = (
        product.variations
        .filter(is_available=True)
        .order_by("created_date")
    )

    # Build a lookup: (variation_id, perk_id) -> enrolment, so the
    # template can check membership without a query per row.
    enrolments_by_key = {}
    for campaign in campaigns:
        for enrolment in campaign.prefetched_enrolments:
            enrolments_by_key[(enrolment.variation_id, campaign.id)] = enrolment

    # Partition variations per campaign into participating / excluded
    # buckets. "Excluded" is the aggregate of the two gates; the
    # template checks each row's individual reason.
    campaign_rows = []
    for campaign in campaigns:
        rows = []
        for var in variations:
            on_sale = (
                var.original_price
                and var.price < var.original_price
            )
            zero_commission = (var.platform_commission_pct or 0) <= 0
            enrolled = (var.id, campaign.id) in enrolments_by_key

            exclusion = None
            if on_sale:
                exclusion = "on_sale"
            elif zero_commission:
                exclusion = "zero_commission"

            rows.append({
                "variation": var,
                "enrolled": enrolled,
                "exclusion": exclusion,
                "enrolment": enrolments_by_key.get((var.id, campaign.id)),
            })

        campaign_rows.append({
            "perk": campaign,
            "rows": rows,
            "enrolment_deadline_passed": (
                campaign.enrolment_deadline is not None
                and now > campaign.enrolment_deadline
            ),
        })

    context = {
        "product": product,
        "campaign_rows": campaign_rows,
        "now": now,
    }
    return render(
        request,
        "artisans/dashboard/partials/_campaign_modal.html",
        context,
    )


@artisan_required
@require_POST
def dashboard_variation_enrol_campaign(request, product_pk, variation_pk, perk_pk):
    """
    Enrol a single variation in a single campaign. POST-only.

    Mirrors dashboard_variation_unenrol_campaign exactly: same
    ownership gate (product__creator=profile), same response
    contract (refreshed variation cards partial), same flash
    message shape.

    The unique constraint `unique_variation_perk_enrolment` makes the
    create idempotent at the DB layer. We check for an existing row
    first anyway so the flash message is honest about whether this
    call actually changed anything ("Enrolled" vs "Already enrolled").

    Enrolment deadline: if the campaign has an enrolment_deadline in
    the past, we refuse. The modal disables the button in this case,
    but the POST is the security boundary — a stale tab can still
    submit.

    enrolled_by is the artisan's user account. This is what the audit
    trail on VariationCampaignEnrolment.enrolled_by is for.
    """
    profile = request.user.creator_profile

    product = get_object_or_404(
        Product, pk=product_pk, creator=profile, is_deleted=False,
    )
    variation = get_object_or_404(
        ProductVariation, pk=variation_pk, product=product,
    )
    perk = get_object_or_404(Perk, pk=perk_pk, is_active=True)

    now = timezone.now()

    # ── Deadline check ──
    if perk.enrolment_deadline and now > perk.enrolment_deadline:
        messages.error(
            request,
            f"活動 {perk.code} 的報名截止日期已過。"
            f"｜The enrolment deadline for {perk.code} has passed.",
        )
        return dashboard_product_campaigns(request, product_pk=variation.product.id)

    # 🚨 LOCKOUT GUARD: Prevent enrolling after campaign has started
    if now >= perk.valid_from:
        messages.error(
            request,
            f"活動 {perk.code} 已經開始，無法再加入。"
            f"｜Campaign {perk.code} has already started. You can no longer opt in.",
        )
        return dashboard_product_campaigns(request, product_pk=variation.product.id)

    # ── Participation gate ──
    if variation.platform_commission_pct is None or variation.platform_commission_pct <= 0:
        messages.error(
            request,
            "此款式佣金為零，不符合活動條件。"
            "｜This variation has zero platform commission and cannot participate.",
        )
    elif (
        variation.original_price
        and variation.price < variation.original_price
    ):
        messages.error(
            request,
            "此款式正在進行匠人特價，無法同時參與平台活動。"
            "｜This variation is on artisan sale and cannot join a platform campaign.",
        )
    else:
        _, created = VariationCampaignEnrolment.objects.get_or_create(
            variation=variation,
            perk=perk,
            defaults={"enrolled_by": request.user},
        )
        if created:
            messages.success(
                request,
                f"已加入活動 {perk.code}。｜Enrolled in {perk.code}.",
            )
        else:
            messages.info(
                request,
                f"此款式已參與活動 {perk.code}。｜Already enrolled in {perk.code}.",
            )

    if request.headers.get("HX-Target") == "campaign-modal-content":
        return dashboard_product_campaigns(request, product_pk=variation.product.id)

    variations = product.variations.all().order_by("created_date")
    return render(
        request,
        "artisans/dashboard/partials/_product_variation_cards.html",
        {
            "product": product,
            "variations": variations,
        },
    )


@artisan_required
def dashboard_blog_list(request):
    """List all of this artisan's own blog posts."""
    profile = request.user.creator_profile

    posts = (
        Post.objects
        .filter(creator=profile, is_deleted=False)
        .order_by('-updated_at')
    )

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'blog',
        'posts': posts,
        'page_title': 'Blog｜筆記',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_blog_panel.html', context)
    return render(request, 'artisans/dashboard/blog.html', context)


@artisan_required
def dashboard_blog_create(request):
    profile = request.user.creator_profile

    if request.method == 'POST':
        form = BlogPostForm(request.POST, request.FILES)
        if form.is_valid():
            with transaction.atomic():
                post = form.save(commit=False)
                post.author = request.user
                post.creator = profile
                post.post_type = 'Blog'
                post.save()
                form.save_m2m()

                duplicate_count = Post.objects.filter(
                    creator=profile,
                    title__iexact=post.title,
                    is_deleted=False,
                ).exclude(pk=post.pk).count()

            messages.success(request, "草稿已儲存。｜Draft saved.")
            if duplicate_count:
                messages.info(
                    request,
                    f"注意：您已有 {duplicate_count} 篇相同標題的筆記（不影響儲存）。"
                    f"｜Note: You already have {duplicate_count} post(s) with the same title (saved anyway)."
                )
            return redirect('a_dashboard_blog')
    else:
        form = BlogPostForm()

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'blog',
        'form': form,
        'is_editing': False,
        'page_title': 'New Post｜新筆記',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_blog_editor_panel.html', context)
    return render(request, 'artisans/dashboard/blog_editor.html', context)


@artisan_required
def dashboard_blog_edit(request, pk):
    """Edit a draft or rejected post. Published/Pending posts are locked."""
    profile = request.user.creator_profile
    post = get_object_or_404(Post, pk=pk, creator=profile)

    if post.status not in ('Draft', 'Rejected'):
        messages.warning(
            request,
            "只有草稿或未通過的筆記可以編輯。｜Only drafts and rejected posts can be edited."
        )
        return redirect('a_dashboard_blog')

    if request.method == 'POST':
        form = BlogPostForm(request.POST, request.FILES, instance=post)
        if form.is_valid():
            with transaction.atomic():
                post = form.save()

                duplicate_count = Post.objects.filter(
                    creator=profile,
                    title__iexact=post.title,
                    is_deleted=False,
                ).exclude(pk=post.pk).count()

            messages.success(request, "筆記已更新。｜Post updated.")
            if duplicate_count:
                messages.info(
                    request,
                    f"注意：您已有 {duplicate_count} 篇相同標題的筆記（不影響儲存）。"
                    f"｜Note: You already have {duplicate_count} post(s) with the same title (saved anyway)."
                )
            return redirect('a_dashboard_blog')
    else:
        form = BlogPostForm(instance=post)

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'blog',
        'form': form,
        'post': post,
        'is_editing': True,
        'page_title': f'Edit: {post.title}｜編輯筆記',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_blog_editor_panel.html', context)
    return render(request, 'artisans/dashboard/blog_editor.html', context)


@artisan_required
@require_POST
def dashboard_blog_submit(request, pk):
    """Submit a draft or rejected post for review."""
    profile = request.user.creator_profile
    post = get_object_or_404(Post, pk=pk, creator=profile)

    if post.status not in ('Draft', 'Rejected'):
        messages.error(request, "此筆記目前無法提交審核。｜This post cannot be submitted now.")
        return redirect('a_dashboard_blog')

    # ── A2: submission-time image requirement ──
    if not post.featured_image:
        messages.error(
            request,
            "提交審核前請先上傳封面圖。"
            "｜Featured image is required before submitting for review."
        )
        return redirect('a_dashboard_blog')

    with transaction.atomic():
        post.status = 'Pending'
        post.save(update_fields=['status'])

        BlogPostReviewLog.objects.create(
            post=post,
            action='submitted',
            actor=request.user,
            note='Author submitted for review.',
        )

    # 🌟 Notification email hook (added in Phase C)
    transaction.on_commit(lambda: send_blog_submission_email_task.delay(post.id))

    messages.success(
        request,
        "已提交審核。管理員會盡快查看。｜Submitted for review."
    )
    return redirect('a_dashboard_blog')


@artisan_required
@require_POST
def dashboard_blog_withdraw(request, pk):
    """Withdraw a post from the review queue and revert to Draft."""
    profile = request.user.creator_profile
    post = get_object_or_404(Post, pk=pk, creator=profile)

    if post.status != 'Pending':
        messages.error(request, "只有待審核的筆記可以撤回。｜Only pending posts can be withdrawn.")
        return redirect('a_dashboard_blog')

    with transaction.atomic():
        post.status = 'Draft'
        post.save(update_fields=['status'])

        BlogPostReviewLog.objects.create(
            post=post,
            action='withdrawn',
            actor=request.user,
            note='Author withdrew the submission.',
        )

    messages.success(request, "已撤回審核。｜Submission withdrawn.")
    return redirect('a_dashboard_blog')


@artisan_required
@require_POST
def dashboard_blog_delete(request, pk):
    """Soft-delete a draft/rejected/unpublished post."""
    profile = request.user.creator_profile
    post = get_object_or_404(Post, pk=pk, creator=profile, is_deleted=False)

    if not post.can_be_deleted_by_artisan:
        messages.error(
            request,
            "只有草稿、未通過或已下架的筆記可以刪除。"
            "｜Only drafts, rejected, or unpublished posts can be deleted."
        )
        return redirect('a_dashboard_blog')

    previous_status = post.status
    title = post.title

    with transaction.atomic():
        post.is_deleted = True
        post.save(update_fields=["is_deleted"])

        BlogPostReviewLog.objects.create(
            post=post,
            action="deleted_by_author",
            actor=request.user,
            note=f"Author soft-deleted post (previous status: {previous_status}).",
        )

    messages.success(request, f"已刪除：{title}｜Deleted.")
    return redirect('a_dashboard_blog')


@artisan_required
@require_POST
def dashboard_blog_bulk_delete_drafts(request):
    """Soft-delete all of this artisan's Draft posts at once."""
    profile = request.user.creator_profile
    drafts = Post.objects.filter(creator=profile, status="Draft", is_deleted=False)

    count = drafts.count()
    if count == 0:
        messages.info(request, "沒有草稿可清除。｜No drafts to clear.")
        return redirect('a_dashboard_blog')

    with transaction.atomic():
        for post in drafts:
            post.is_deleted = True
            post.save(update_fields=["is_deleted"])
            BlogPostReviewLog.objects.create(
                post=post,
                action="deleted_by_author",
                actor=request.user,
                note="Author bulk-cleared drafts.",
            )

    messages.success(request, f"已清除 {count} 篇草稿。｜Cleared {count} draft(s).")
    return redirect('a_dashboard_blog')


@artisan_required
def dashboard_profile_edit(request):
    profile = request.user.creator_profile

    if request.method == 'POST':
        form = CreatorProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "您的匠人檔案已更新。｜Profile updated successfully.")

            # Redirect to refresh the view (avoids re-POST on refresh)
            url = reverse('a_dashboard_profile')
            if request.headers.get('HX-Request'):
                response = HttpResponse("", status=200)
                response['HX-Redirect'] = url
                return response
            return redirect('a_dashboard_profile')
    else:
        form = CreatorProfileForm(instance=profile)

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'profile',
        'form': form,
        'page_title': 'Profile｜匠人檔案',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_profile_panel.html', context)
    return render(request, 'artisans/dashboard/profile.html', context)


@artisan_required
def dashboard_messages(request):
    """
    Artisan inbox: thread list plus, when ?order_product=<id> is present,
    the active thread's messages.
    """
    profile = request.user.creator_profile
    order_product_id = request.GET.get("order_product")

    # One row per OrderProduct that has messages.
    thread_rows = list(
        ArtisanChatMessage.objects
        .filter(artisan=profile, order_product__isnull=False)
        .values(
            "order_product", 
            "order_product__order__order_number", 
            "order_product__product__product_name", 
            "customer"
        )
        .annotate(
            last_at=Max("created_at"), 
            unread=Count(
                "id", 
                filter=Q(is_read=False) & ~Q(sender=profile.user)
            )
        )
        .order_by("-last_at")
    )

    # Fetch the Accounts in one query
    customer_ids = [row["customer"] for row in thread_rows]
    customers_by_id = {u.id: u for u in Account.objects.filter(id__in=customer_ids)}
    for row in thread_rows:
        row["customer_obj"] = customers_by_id.get(row["customer"])

    active_customer = None
    active_line = None
    active_messages = ArtisanChatMessage.objects.none()

    if order_product_id:
        active_line = OrderProduct.objects.filter(id=order_product_id, fulfilled_by=profile).select_related("order", "product").first()
        if active_line:
            active_customer = active_line.order.user
            
            # 🌟 FIX: Include messages for this line, OR old messages from this customer with no line attached
            active_messages = (
                ArtisanChatMessage.objects
                .filter(artisan=profile, customer=active_customer)
                .filter(Q(order_product=active_line) | Q(order_product__isnull=True))
                .select_related("sender")
                .order_by("created_at")
            )
            
            ArtisanChatMessage.objects.filter(
                artisan=profile,
                customer=active_customer,
                is_read=False,
            ).update(is_read=True)

    context = artisan_dashboard_context(request)
    context.update({
        "active_section": "messages",
        "threads": thread_rows,
        "active_customer": active_customer,
        "active_line": active_line,
        "active_messages": active_messages,
        "page_title": "Messages｜訊息",
    })

    if request.headers.get("HX-Request"):
        target = request.headers.get("HX-Target")
        
        # 1. Clicking a specific thread inside the messages page
        if target == "artisan-chat-section":
            context["is_thread_swap"] = True  # 🌟 Allow OOB swap here
            return render(request, "artisans/dashboard/partials/_artisan_chat_section.html", context)
            
        # 2. Clicking the "Messages" tab from another page
        elif target == "dashboard-main":
            context["is_thread_swap"] = False # 🌟 Do NOT OOB swap here
            return render(request, "artisans/dashboard/partials/_messages_tabs.html", context)
            
        # 3. Default fallback
        context["is_thread_swap"] = False
        return render(request, "artisans/dashboard/partials/_messages_tabs.html", context)
        
    return render(request, "artisans/dashboard/messages.html", context)


@artisan_required
@require_POST
def dashboard_messages_send(request, customer_id):
    profile = request.user.creator_profile
    customer = get_object_or_404(Account, pk=customer_id)
    order_product_id = request.POST.get("order_product_id")
    linked_line = get_object_or_404(OrderProduct, pk=order_product_id, fulfilled_by=profile)

    content = (request.POST.get("content") or "").strip()
    image = request.FILES.get("image")

    if not content and not image:
        messages.error(request, "Message cannot be empty.｜訊息不得為空。")
        return redirect(f"{reverse('a_dashboard_messages')}?order_product={linked_line.id}")

    try:
        ArtisanChatMessage.objects.create(
            artisan=profile,
            customer=customer,
            sender=request.user,
            content=content,
            image=image,
            order_product=linked_line,
            is_read=False,
        )
    except ValidationError:
        messages.error(request, "The attached file is not a readable image.")
        return redirect(f"{reverse('a_dashboard_messages')}?order_product={linked_line.id}")

    if request.headers.get("HX-Request"):
        active_messages = (
            ArtisanChatMessage.objects
            .filter(artisan=profile, order_product=linked_line)
            .select_related("sender")
        )
        return render(request, "artisans/dashboard/partials/_artisan_message_list.html", {
            "active_messages": active_messages,
        })

    return redirect(f"{reverse('a_dashboard_messages')}?order_product={linked_line.id}")
    

@artisan_required
def dashboard_messages_admin(request):
    """
    Artisan's thread with the platform admin.

    There is one thread — keyed on the artisan alone. No customer
    picker, no URL parameter. Opening the view flips every unread
    admin-authored message to read; artisan-authored messages are
    already is_read=True and are unaffected.

    This is a sibling of dashboard_messages (the customer thread).
    Do not merge them, and do not repoint either at the other model.
    """
    profile = request.user.creator_profile

    messages_qs = (
        ArtisanAdminMessage.objects
        .filter(artisan=profile)
        .select_related("sender")
    )

    ArtisanAdminMessage.objects.filter(
        artisan=profile,
        is_read=False,
    ).exclude(sender=profile.user).update(is_read=True)

    context = artisan_dashboard_context(request)
    context.update({
        "active_section": "messages_admin",
        "admin_messages": messages_qs,
        "page_title": "Admin Thread｜平台對話",
    })

    if request.headers.get("HX-Request"):
        # HTMX swaps only the inner content
        return render(request, "artisans/dashboard/partials/_messages_tabs.html", context)
    # Full page load gets the container
    return render(request, "artisans/dashboard/messages_admin.html", context)


@artisan_required
@require_POST
def dashboard_messages_admin_send(request):
    """
    Create a message from this artisan to the platform admin.

    The sender is the artisan; is_read is False because the
    *recipient* (the admin) has not yet read it. The admin-side
    unread counter flips when the admin opens the artisan's
    thread (accounts.views.dashboard, subpage="artisan_messages").

    Image attachments are accepted (Backlog 3b-bis). A message
    may be image-only — content is no longer required as long as
    an image is attached. Corrupt images are rejected by the
    pre_save receiver (creators.signals.
    validate_artisan_admin_message_image) and surfaced via
    messages.error + redirect.

    HTMX (Session 9): on HX-Request, both success and validation
    error return the message-list partial (_messages_admin_list.html)
    for swapping into #admin-message-list. The error path also
    includes an OOB error banner and a textarea OOB that restores
    the user's typed content. Non-HTMX POST keeps the original
    redirect behaviour.
    """
    profile = request.user.creator_profile

    content = (request.POST.get("content") or "").strip()
    image = request.FILES.get("image")

    is_htmx = request.headers.get("HX-Request") is not None
    list_partial = "artisans/dashboard/partials/_messages_admin_list.html"

    def _render_list(error_message=None):
        admin_messages = (
            ArtisanAdminMessage.objects
            .filter(artisan=profile)
            .select_related("sender")
        )
        ctx = {"admin_messages": admin_messages}
        if error_message is not None:
            ctx["error_message"] = error_message
            ctx["restore_content"] = (request.POST.get("content") or "")
        return render(request, list_partial, ctx)

    if not content and not image:
        msg = "Message cannot be empty.｜訊息不得為空。"
        if is_htmx:
            return _render_list(error_message=msg)
        messages.error(request, msg)
        return redirect("a_dashboard_messages_admin")

    try:
        ArtisanAdminMessage.objects.create(
            artisan=profile,
            sender=request.user,
            content=content,
            image=image,
            is_read=False,
        )
    except ValidationError:
        msg = (
            "The attached file is not a readable image.｜"
            "所附加的檔案不是可讀取的圖片。"
        )
        if is_htmx:
            return _render_list(error_message=msg)
        messages.error(request, msg)
        return redirect("a_dashboard_messages_admin")

    if is_htmx:
        response = _render_list()
        response["HX-Trigger"] = json.dumps({"adminMessageSent": True})
        return response

    return redirect("a_dashboard_messages_admin")


# Product Registration
@artisan_required
def dashboard_products_list(request):
    """List this artisan's products, all statuses."""
    profile = request.user.creator_profile
    products = (
        Product.objects
        .filter(creator=profile, is_deleted=False)
        .order_by('-modified_date')
    )

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'products',
        'products': products,
        'page_title': 'Products｜作品',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_products_panel.html', context)
    return render(request, 'artisans/dashboard/products.html', context)


@artisan_required
def dashboard_product_create(request):
    """
    Phase 1: create the product shell with metadata.
    Variations are added afterwards (on the edit page).
    """
    profile = request.user.creator_profile

    if request.method == 'POST':
        form = ArtisanProductForm(request.POST, request.FILES, artisan=profile)
        if form.is_valid():
            try:
                with transaction.atomic():
                    product = form.save()
                    # Product-level gallery images
                    for f in request.FILES.getlist('gallery_images'):
                        ProductGallery.objects.create(product=product, image=f)
            except IntegrityError as e:
                msg = str(e)
                if 'product_name' in msg:
                    form.add_error(
                        'product_name',
                        "此作品名稱已被使用。｜This product name is already in use."
                    )
                elif 'slug' in msg:
                    form.add_error(
                        None,
                        "網址代稱衝突，請稍後再試。｜URL slug conflict. Please try again."
                    )
                else:
                    raise  # Unknown integrity error — re-raise
            else:
                messages.success(
                    request,
                    "作品已建立為草稿。現在可以新增款式。｜Product created as draft. Now add variations."
                )
                return redirect('a_dashboard_product_edit', pk=product.pk)
    else:
        form = ArtisanProductForm(artisan=profile)

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'products',
        'form': form,
        'is_editing': False,
        'page_title': 'New Product｜新作品',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_product_editor_panel.html', context)
    return render(request, 'artisans/dashboard/product_editor.html', context)


@artisan_required
def dashboard_product_edit(request, pk):
    """
    Phase 2: edit metadata + manage variations via dedicated endpoints.

    The 'save_and_submit' action is one of the two submit paths; the
    other is dashboard_product_submit. Both run the same pre-submit
    deliverability guard and the same DRAFT → PENDING promotion, inside
    the same atomic block as the product status flip. Changing one and
    not the other is a drift that the transition table's "row to pin
    hardest" exists to catch; the comparison test in
    test_vault_upload_draft_status.py runs both and asserts they agree.
    """
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if not product.is_editable_by_artisan:
        messages.warning(
            request,
            "只有草稿、未通過或已下架的作品可以編輯。｜Only drafts, rejected, or unpublished products can be edited."
        )
        return redirect('a_dashboard_products')

    if request.method == 'POST':
        is_submitting = request.POST.get('action') == 'save_and_submit'

        form = ArtisanProductForm(
            request.POST, request.FILES, 
            instance=product, artisan=profile,
            require_image=is_submitting,
        )
        if form.is_valid():
            try:
                with transaction.atomic():
                    form.save()
                    for f in request.FILES.getlist('gallery_images'):
                        ProductGallery.objects.create(product=product, image=f)
            except IntegrityError as e:
                msg = str(e)
                if 'product_name' in msg:
                    form.add_error(
                        'product_name',
                        "此作品名稱已被使用。｜This product name is already in use."
                    )
                elif 'slug' in msg:
                    form.add_error(
                        None,
                        "網址代稱衝突，請稍後再試。｜URL slug conflict. Please try again."
                    )
                else:
                    raise
            else:
                if is_submitting:
                    if not _sellable_variations(product).exists():
                        messages.error(
                            request,
                            "提交前請至少新增一個有庫存的款式。｜Add at least one variation with available stock before submitting."
                        )
                    else:
                        # ── Pre-submit deliverability guard (same as
                        # dashboard_product_submit) ──
                        missing = _missing_instant_deliverables(product)
                        if missing.exists():
                            skus = ", ".join(v.get_sku() for v in missing)
                            messages.error(
                                request,
                                f"以下款式尚未上傳電子檔案，無法提交審核：{skus}。"
                                f"｜These variations have no vault file and cannot be submitted: "
                                f"{skus}.",
                            )
                        else:
                            with transaction.atomic():
                                product.status = 'Pending'
                                product.submitted_at = timezone.now()
                                product.save(update_fields=['status', 'submitted_at'])

                                # ── Promote DRAFT uploads to PENDING,
                                # same transaction (same as
                                # dashboard_product_submit) ──
                                ArtisanVaultUpload.objects.filter(
                                    product=product, status="DRAFT",
                                ).update(
                                    status="PENDING",
                                    submitted_at=timezone.now(),
                                )

                                ProductReviewLog.objects.create(
                                    product=product,
                                    action='submitted',
                                    actor=request.user,
                                    note='Author submitted for review.',
                                )

                            transaction.on_commit(
                                lambda: send_product_submission_email_task.delay(product.id)
                            )

                            messages.success(request, "已提交審核。｜Submitted for review.")
                            return redirect('a_dashboard_products')

                else:
                    # Plain "Save Draft" — stay on the edit page
                    messages.success(request, "作品已更新。｜Product updated.")
                    return redirect('a_dashboard_product_edit', pk=product.pk)
    else:
        form = ArtisanProductForm(instance=product, artisan=profile)

    variations = product.variations.all().order_by('created_date')
    gallery_images = product.productgallery_set.all()

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'products',
        'form': form,
        'product': product,
        'variations': variations,
        'gallery_images': gallery_images,
        'is_editing': True,
        'page_title': f'Edit: {product.product_name}｜編輯作品',
        'variation_form': ProductVariationForm(),
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_product_editor_panel.html', context)
    return render(request, 'artisans/dashboard/product_editor.html', context)


@artisan_required
@require_POST
def dashboard_product_variation_add(request, pk):
    """Add a variation to a draft/rejected/unpublished product."""
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if not product.is_editable_by_artisan:
        return JsonResponse(
            {'error': '此作品目前無法編輯。｜Product cannot be edited now.'},
            status=403,
        )

    form = ProductVariationForm(request.POST, request.FILES)
    form._product = product
    if not form.is_valid():
        # Return errors as JSON for the modal to display
        return JsonResponse({'errors': form.errors}, status=400)

    try:
        with transaction.atomic():
            variation = form.save(commit=False)
            variation.product = product
            variation.save()
            for f in request.FILES.getlist('variation_gallery_images'):
                ProductVariationGallery.objects.create(product_variation=variation, image=f)

    except IntegrityError:
        return JsonResponse(
            {'error': '此款式組合已存在，請勿重複。｜A variation with this combination already exists.'},
            status=400,
        )

    # Return the refreshed cards partial
    variations = product.variations.all().order_by('created_date')
    return render(request, 'artisans/dashboard/partials/_product_variation_cards.html', {
        'product': product,
        'variations': variations,
    })


@artisan_required
@require_POST
def dashboard_product_variation_edit(request, pk, variation_pk):
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if not product.is_editable_by_artisan:
        return JsonResponse(
            {'error': '此作品目前無法編輯。｜Product cannot be edited now.'},
            status=403,
        )

    variation = get_object_or_404(ProductVariation, pk=variation_pk, product=product)
    form = ProductVariationForm(request.POST, request.FILES, instance=variation)
    form._product = product
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)

    try:
        with transaction.atomic():
            form.save()
            for f in request.FILES.getlist('variation_gallery_images'):
                ProductVariationGallery.objects.create(product_variation=variation, image=f)
    except IntegrityError:
        return JsonResponse(
            {'error': '此款式組合已存在，請勿重複。｜A variation with this combination already exists.'},
            status=400,
        )

    variations = product.variations.all().order_by('created_date')
    return render(request, 'artisans/dashboard/partials/_product_variation_cards.html', {
        'product': product,
        'variations': variations,
    })


@artisan_required
@require_POST
def dashboard_product_variation_remove(request, pk, variation_pk):
    """Delete a variation from a draft/rejected/unpublished product."""
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if not product.is_editable_by_artisan:
        return JsonResponse(
            {'error': '此作品目前無法編輯。｜Product cannot be edited now.'},
            status=403,
        )

    variation = get_object_or_404(ProductVariation, pk=variation_pk, product=product)
    variation.delete()

    variations = product.variations.all().order_by('created_date')
    return render(request, 'artisans/dashboard/partials/_product_variation_cards.html', {
        'product': product,
        'variations': variations,
    })


@artisan_required
@require_POST
def dashboard_product_gallery_delete(request, pk, gallery_pk):
    """Delete a single ProductGallery image from a draft/rejected/unpublished product."""
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if not product.is_editable_by_artisan:
        return JsonResponse(
            {'error': '此作品目前無法編輯。｜Product cannot be edited now.'},
            status=403,
        )

    gallery_image = get_object_or_404(
        ProductGallery, pk=gallery_pk, product=product,
    )

    # ── Delete the DB row. The file_cleanup post_delete hook
    #    removes the file from storage (see note below).
    gallery_image.delete()

    # Return the refreshed gallery grid (HTMX swaps it in place).
    gallery_images = product.productgallery_set.all()
    return render(request, 'artisans/dashboard/partials/_product_gallery_grid.html', {
        'product': product,
        'gallery_images': gallery_images,
    })


def _missing_instant_deliverables(product):
    """
    The variations on this product that cannot be delivered if the
    product is submitted now, as a queryset.

    Only meaningful for a digital product whose fulfilment type is
    INSTANT. Every is_available=True variation must point at a vault
    file — either an already-approved ProductVariation.digital_file_path,
    or a DRAFT/PENDING ArtisanVaultUpload for that variation that will
    become live once approved.

    CUSTOM and physical products return an empty queryset. CUSTOM has no
    per-variation file: the file is per-order and is staged after
    purchase. Physical products have no file at all.

    This is the pre-submit guard the A/B/C memo specifies. Before it,
    a Draft product could change is_physical / is_digital freely, be
    submitted with a digital product_kind and one variation that has
    no vault file, reach Pending, be approved, go live, and fail at
    download time. The guard closes that gap at the point of submit,
    which is the last point before the admin sees the product.

    is_available=True is the filter, not an accident: a variation the
    artisan has deliberately withdrawn from sale is not a delivery
    obligation, and demanding a file for it would force the artisan to
    either re-upload a file they do not intend to deliver or delete a
    variation they are keeping for reference.
    """
    if not (product.is_digital and product.digital_fulfillment_type == "INSTANT"):
        return product.variations.none()

    return (
        product.variations
        .filter(is_available=True)
        .filter(Q(digital_file_path="") | Q(digital_file_path__isnull=True))
        .exclude(
            vault_uploads__status__in=["DRAFT", "PENDING"],
        )
    )


def _sellable_variations(product):
    """至少一個可售款式：上架中 且 庫存 > 0。
    INSTANT 電子產品 save() 會強制 stock=1，因此 stock__gt=0 對兩種類型都成立。"""
    return product.variations.filter(is_available=True, stock__gt=0)


@artisan_required
@require_POST
def dashboard_product_submit(request, pk):
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if not product.is_editable_by_artisan:
        messages.error(request, "此作品目前無法提交審核。")
        return redirect('a_dashboard_products')

    # ── A2: submission-time image requirement ──
    if not product.images:
        messages.error(
            request,
            "提交審核前請先上傳作品主視覺。"
            "｜Featured image is required before submitting for review."
        )
        return redirect('a_dashboard_products')

    if not _sellable_variations(product).exists():
        messages.error(
            request,
            "提交前請至少新增一個有庫存的款式。｜Add at least one variation with available stock before submitting."
        )
        return redirect('a_dashboard_products')

    # ── Pre-submit deliverability guard ──
    # Every available variation on an INSTANT digital product must
    # have a live vault file or a DRAFT/PENDING upload that will
    # become one on approval. Without this, a Draft product can change
    # product_kind freely, be submitted with a digital product_kind and
    # one variation that has no vault file, reach Pending, be approved,
    # go live, and fail at download time. See _missing_instant_deliverables.
    missing = _missing_instant_deliverables(product)
    if missing.exists():
        skus = ", ".join(v.get_sku() for v in missing)
        messages.error(
            request,
            f"以下款式尚未上傳電子檔案，無法提交審核：{skus}。"
            f"｜These variations have no vault file and cannot be submitted: "
            f"{skus}.",
        )
        return redirect('a_dashboard_products')

    with transaction.atomic():
        product.status = 'Pending'
        product.submitted_at = timezone.now()
        product.save(update_fields=['status', 'submitted_at'])

        # ── Promote DRAFT uploads to PENDING, same transaction ──
        # The promotion must be inside this atomic block, not on
        # on_commit, so a crash between the two writes leaves neither
        # applied. An admin email pointing at a PENDING file whose
        # product reverted to Draft is the failure mode this
        # transaction ordering exists to prevent.
        ArtisanVaultUpload.objects.filter(
            product=product, status="DRAFT",
        ).update(
            status="PENDING",
            submitted_at=timezone.now(),
        )

        ProductReviewLog.objects.create(
            product=product,
            action='submitted',
            actor=request.user,
            note='Author submitted for review.',
        )

    transaction.on_commit(
        lambda: send_product_submission_email_task.delay(product.id)
    )

    messages.success(request, "已提交審核。｜Submitted for review.")
    return redirect('a_dashboard_products')


@artisan_required
@require_POST
def dashboard_product_withdraw(request, pk):
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if product.status != 'Pending':
        messages.error(request, "只有待審核的作品可以撤回。")
        return redirect('a_dashboard_products')

    with transaction.atomic():
        product.status = 'Draft'
        product.save(update_fields=['status'])

        # ── Demote PENDING uploads to DRAFT, same transaction ──
        # Symmetric with the promotion on submit. Without this, a
        # withdraw leaves the uploads PENDING and they remain in the
        # admin review queue for a product that has been pulled back
        # to Draft. The admin would approve a file for a Draft
        # product — the approve view already refuses a variation-
        # scoped upload whose product is not Pending, so nothing
        # would actually go live, but the file sits in the queue
        # uselessly and the artisan's Staged badge reads 0 while the
        # admin's pending badge reads >0. The demotion closes both.
        ArtisanVaultUpload.objects.filter(
            product=product, status="PENDING",
        ).update(status="DRAFT")

        ProductReviewLog.objects.create(
            product=product,
            action='withdrawn',
            actor=request.user,
            note='Author withdrew the submission.',
        )

    messages.success(request, "已撤回審核。｜Submission withdrawn.")
    return redirect('a_dashboard_products')


@artisan_required
@require_POST
def dashboard_product_delete(request, pk):
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if product.status not in ("Draft", "Rejected", "Unpublished"):
        messages.error(request, "只有草稿、未通過或已下架的作品可以刪除。")
        return redirect("a_dashboard_products")

    previous_status = product.status
    title = product.product_name

    with transaction.atomic():
        product.is_deleted = True
        product.is_active = False
        product.save(update_fields=["is_deleted", "is_active"])

        ProductReviewLog.objects.create(
            product=product,
            action="deleted_by_author",
            actor=request.user,
            note=f"Author soft-deleted product (previous status: {previous_status}).",
        )

    messages.success(request, f"已刪除：{title}｜Deleted.")
    return redirect("a_dashboard_products")


@artisan_required
def dashboard_product_stock_edit(request, pk):
    """Renders the stock-edit modal, or saves on POST."""
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if product.status != "Published":
        messages.error(request, "只有已發布的作品可以調整庫存。｜Only published products can have their stock adjusted.")
        return redirect("a_dashboard_products")

    variations = product.variations.all().order_by("created_date")

    if request.method == "POST":
        updated = 0
        for v in variations:
            field_name = f"stock_{v.id}"
            if field_name in request.POST:
                try:
                    new_stock = int(request.POST[field_name])
                except (ValueError, TypeError):
                    continue

                reserved = (
                    OrderProduct.objects
                    .filter(product_variation=v, is_dispatched=False)
                    .filter(order__is_ordered=True)  # 僅計已付款訂單（Hold_Pending 自動排除）
                    .exclude(order__order_status__in=["Cancelled", "Refunded"])
                    .aggregate(total=Sum("quantity"))["total"] or 0
                )
                if new_stock < reserved:
                    messages.error(
                        request,
                        f"{v.get_sku()} 尚有 {reserved} 件已付款未發貨訂單，庫存不可低於此數。"
                        f"｜{reserved} paid, undispatched order(s) exist; stock cannot go below this."
                    )
                    continue

                if new_stock < 0:
                    new_stock = 0
                if new_stock != v.stock:
                    v.stock = new_stock
                    # Respect the instant-digital rule: force stock=1
                    if v.product.is_digital and v.product.digital_fulfillment_type == "INSTANT" and not v.product.is_voucher:
                        v.stock = 1
                    v.save(update_fields=["stock"])
                    updated += 1

        messages.success(request, f"已更新 {updated} 個款式的庫存。｜Updated stock for {updated} variation(s).")
        return redirect("a_dashboard_products")

    # GET: render the modal content (returns a partial for the modal)
    context = {
        "product": product,
        "variations": variations,
    }
    return render(request, "artisans/dashboard/partials/_product_stock_modal.html", context)


@artisan_required
@require_POST
def dashboard_product_request_deactivation(request, pk):
    profile = request.user.creator_profile
    product = get_object_or_404(Product, pk=pk, creator=profile, is_deleted=False)

    if product.status != "Published":
        messages.error(request, "只有已發布的作品可以申請下架。")
        return redirect("a_dashboard_products")

    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "請說明下架原因。｜Please provide a reason.")
        return redirect("a_dashboard_products")

    # Actually — we want to allow re-requesting after a rejection, so we'd check
    # whether the most recent log entry is an outstanding request.
    latest = product.review_logs.order_by("-created_at").first()
    if latest and latest.action == "deactivation_requested":
        messages.info(request, "您已提交下架請求，管理員將盡快處理。｜Request already pending.")
        return redirect("a_dashboard_products")

    with transaction.atomic():
        ProductReviewLog.objects.create(
            product=product,
            action="deactivation_requested",
            actor=request.user,
            note=reason,
        )

        transaction.on_commit(
            lambda: send_product_deactivation_request_email_task.delay(product.id)
        )

    messages.success(request, "已提交下架請求，管理員將盡快處理。｜Deactivation request submitted.")
    return redirect("a_dashboard_products")


# ═══════════════════════════════════════════════════════════════════════════
# VAULT UPLOAD — artisan staging flow
# ═══════════════════════════════════════════════════════════════════════════

@artisan_required
def dashboard_product_variation_upload_vault(request, pk, variation_pk):
    """
    GET:  return the vault-upload modal body with a fresh form, for HTMX
          to swap into #vault-upload-modal-body.
    POST: validate + stage the submission, then return the refreshed
          variation-cards partial with HX-Retarget so the modal closes
          naturally with the swap.

    Only applies to digital products and to products the artisan may
    still edit (Draft, Rejected, Unpublished). Non-digital products
    404; a Pending or Published product is refused with a warning and a
    redirect. The two refusals are different: a forged POST against a
    product in a locked state resolves the URL but is told it cannot
    upload, while a forged POST against another artisan's product sees
    the same 404 as a missing product.

    New rows start in the status _initial_upload_status chooses:
    DRAFT for every upload that reaches this view, PENDING only for the
    order-product-scoped sibling view. The admin notification fires only
    for PENDING. CUSTOM uploads go through
    dashboard_order_product_upload_vault, which never reaches this
    view.
    """
    profile = request.user.creator_profile

    product = get_object_or_404(
        Product,
        pk=pk,
        creator=profile,
        is_deleted=False,
        is_digital=True,
    )
    variation = get_object_or_404(
        ProductVariation, pk=variation_pk, product=product,
    )

    cards_template = "artisans/dashboard/partials/_product_variation_cards.html"
    form_template = "artisans/dashboard/partials/_vault_upload_form.html"

    if not product.is_editable_by_artisan:
        messages.warning(
            request,
            "此作品目前無法上傳檔案（僅限草稿、未通過或已下架的作品）。"
            "｜This product cannot accept uploads right now (only Draft, "
            "Rejected, or Unpublished products can).",
        )
        return redirect("a_dashboard_products")

    # ── POST: process the submission ──────────────────────────────
    if request.method == "POST":
        form = ArtisanVaultUploadForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                self_supersede_and_create(
                    profile=profile,
                    product=product,
                    variation=variation,
                    form=form,
                )
            except IntegrityError:
                # Race with a concurrent upload for the same variation
                # from another tab. The partial unique constraint is the
                # guard; the correct recovery is to retry the supersession
                # once (the second call's select_for_update will see the
                # committed PENDING row and flip it to SUPERSEDED before
                # creating the new one). If the retry also fails
                # (three-way race, e.g. a third tab), the exception
                # propagates and the view returns 500 — acceptable
                # for a behaviour this rare; the constraint has still
                # protected the data.
                self_supersede_and_create(
                    profile=profile,
                    product=product,
                    variation=variation,
                    form=form,
                )
            # ── Notify admin after the transaction commits ────────
            # Fetch the newly created PENDING row to get its id for
            # the notification. This is safe immediately after the
            # helper returns — no other writer can create a second
            # PENDING for this variation (partial unique constraint),
            # so `.get()` cannot race here.
            variations = product.variations.all().order_by("created_date")
            response = render(request, cards_template, {
                "product": product,
                "variations": variations,
            })
            response["HX-Retarget"] = "#variation-cards-container"
            return response

        # Invalid: re-render the modal body with errors visible.
        return render(request, form_template, {
            "form": form,
            "product": product,
            "variation": variation,
            "upload_post_url": reverse(
                "a_dashboard_product_variation_upload_vault",
                args=[product.id, variation.id],
            ),
        })

    # ── GET: render empty form for the modal body ─────────────────
    form = ArtisanVaultUploadForm()
    return render(request, form_template, {
        "form": form,
        "product": product,
        "variation": variation,
        "upload_post_url": reverse(
            "a_dashboard_product_variation_upload_vault",
            args=[product.id, variation.id],
        ),
    })


def _initial_upload_status(product, order_product):
    """
    The status a new ArtisanVaultUpload row starts in.

    CUSTOM uploads are order-product-scoped: the product is live and
    the order line already exists, so the file is under review from
    the moment it is staged. Those always start PENDING.

    Every other upload reaches this helper only for a Draft, Rejected,
    or Unpublished product — a Pending or Published product is refused
    by the is_editable_by_artisan guard in
    dashboard_product_variation_upload_vault before the helper is
    called. Those start DRAFT: the file sits in staging until the
    submit view promotes it, so it never enters the admin queue before
    the product is resubmitted.

    There is no "Pending → PENDING" branch here. A Pending product
    cannot accept an upload at all: it is under admin review, and its
    variations and metadata are locked by the same
    is_editable_by_artisan predicate. The memo's transition table
    named a Pending-upload row; the code that would have served it
    is this branch, and it was never reachable. Removed in the
    correction commit that added this docstring paragraph.
    """
    if order_product is not None:
        return "PENDING"
    return "DRAFT"


def self_supersede_and_create(*, profile, product, variation, form, order_product=None):
    """
    Small helper: supersede any existing PENDING upload for this target
    (deleting its staged file if one exists), then create the new
    ArtisanVaultUpload row.

    Both actions inside a single transaction so a failure leaves no
    half-superseded state. Filesystem deletions are done in-line and
    are already idempotent (missing_ok=True); a failure there is
    logged but does not roll back the DB — a stray file in _pending/
    is harmless and will be caught by the sweeper command when it
    lands.

    Supersession target: when order_product is set, the supersession
    filter is order_product=order_product; otherwise it is
    variation=variation (the original INSTANT-path behaviour). The
    branch is required because a single variation can host multiple
    CUSTOM order lines, each with its own order-product-scoped PENDING
    upload (per the unique_pending_upload_per_order_product constraint).
    Filtering by variation on the CUSTOM path would supersede the
    wrong line's upload — a silent data bug, not an error. See the
    CUSTOM pipeline v2 handoff.

    The filter widens to status__in=["DRAFT", "PENDING"] so an
    artisan re-uploading during the Draft build-up supersedes the
    earlier DRAFT row. CUSTOM rows never hold a DRAFT, so widening
    the filter there is inert; the branch stays symmetric for the
    reader.
    """
    pending_root = Path(settings.XINDENG_VAULT_ROOT) / "_pending"

    with transaction.atomic():
        supersede_qs = ArtisanVaultUpload.objects.select_for_update()
        if order_product is not None:
            supersede_qs = supersede_qs.filter(
                order_product=order_product,
                status__in=["DRAFT", "PENDING"],
            )
        else:
            supersede_qs = supersede_qs.filter(
                variation=variation,
                status__in=["DRAFT", "PENDING"],
            )
        existing = supersede_qs.first()

        if existing is not None:
            if existing.staged_filename:
                old_path = pending_root / existing.staged_filename
                try:
                    old_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(
                        "Could not delete superseded staged file %s: %s",
                        old_path, exc,
                    )
            existing.status = "SUPERSEDED"
            existing.review_note = "Superseded by a newer upload from the artisan."
            existing.reviewed_at = timezone.now()
            existing.save(update_fields=["status", "review_note", "reviewed_at"])

        upload_type = form.cleaned_data["upload_type"]

        # Shared kwargs for both create branches. order_product is
        # None for the INSTANT path and a real FK for the CUSTOM path;
        # passing None to a nullable FK is a no-op on the row.
        common_kwargs = {
            "artisan": profile,
            "product": product,
            "variation": variation,
            "order_product": order_product,
            "status": _initial_upload_status(product, order_product),
        }

        if upload_type == "DIRECT":
            uploaded = form.cleaned_data["file"]
            original_name = uploaded.name or "upload"
            ext = original_name.rsplit(".", 1)[-1].lower()

            staged_name = f"{uuid.uuid4()}.{ext}"
            pending_root.mkdir(parents=True, exist_ok=True)
            dest_path = pending_root / staged_name

            hasher = hashlib.sha256()
            final_size = 0
            with open(dest_path, "wb") as dest:
                for chunk in uploaded.chunks():
                    hasher.update(chunk)
                    dest.write(chunk)
                    final_size += len(chunk)

            ArtisanVaultUpload.objects.create(
                **common_kwargs,
                storage_kind="LOCAL",
                staged_filename=staged_name,
                original_filename=original_name,
                file_size=final_size,
                checksum=hasher.hexdigest(),
            )
        else:  # EXTERNAL
            ArtisanVaultUpload.objects.create(
                **common_kwargs,
                storage_kind="EXTERNAL_PENDING",
                staged_filename="",
                original_filename="",
                file_size=0,
                checksum=(form.cleaned_data.get("checksum") or "").strip(),
                external_url=form.cleaned_data["external_url"],
            )


@artisan_required
def dashboard_order_product_upload_vault(request, order_product_id):
    """
    GET:  return the vault-upload modal body with a fresh form, for HTMX
          to swap into the artisan orders dashboard's shared modal.
    POST: validate + stage the submission with order_product set, then
          return the refreshed pending-custom-digital partial with
          HX-Retarget so the modal closes naturally with the swap.

    This is the order-product-scoped sibling of
    dashboard_product_variation_upload_vault. The difference is the
    target: this view stages a file against a specific CUSTOM order
    line (OrderProduct), not against a ProductVariation. The distinction
    is load-bearing for the CUSTOM pipeline: the approve view branches
    on upload.order_product_id to decide whether to write
    OrderProduct.digital_file_path (this path) or
    ProductVariation.digital_file_path (the variation path). Without
    this view, the artisan has no way to set order_product at creation,
    and the approve branch always falls through to the variation path.
    New rows from this view are always PENDING:
    _initial_upload_status returns PENDING unconditionally when
    order_product is set, so the CUSTOM path never produces a DRAFT.
    CUSTOM is reviewable from the moment it is staged because the order
    line already exists; the product is already Published and cannot
    enter the Draft → submit → review lifecycle that DRAFT exists to
    serve.
    See the CUSTOM pipeline v2 handoff.

    Only applies to CUSTOM digital lines. Non-CUSTOM lines 404 — the
    dashboard hides the button, and the check here closes the
    forged-POST path. A line whose fulfilled_by is not this artisan
    also 404s (get_object_or_404 with the ownership filter), so a
    guessed id cannot stage a file against another artisan's order.
    """
    profile = request.user.creator_profile

    line = get_object_or_404(
        OrderProduct,
        id=order_product_id,
        fulfilled_by=profile,
    )

    # Forged-POST guard, mirroring the variation view's is_digital=True.
    if not (
        line.product.is_digital
        and line.product.digital_fulfillment_type == "CUSTOM"
    ):
        raise Http404(
            "This order line is not a CUSTOM digital line."
        )

    product = line.product
    variation = line.product_variation

    pending_partial = "artisans/dashboard/partials/_pending_custom_digital_rows.html"
    form_template = "artisans/dashboard/partials/_vault_upload_form.html"

    # The form template renders into #vault-upload-modal-body on the
    # variation page; on the orders dashboard it targets
    # #order-product-vault-upload-modal-body. Keep the two containers
    # separate so the two modals can be open on different pages without
    # cross-targeting.
    form_context = {
        "form": None,  # filled per branch below
        "product": product,
        "variation": variation,
        "order_product": line,
        "upload_post_url": reverse(
            "a_dashboard_order_product_upload_vault",
            args=[order_product_id],
        ),
        "upload_target": "#order-product-vault-upload-modal-body",
    }

    if request.method == "POST":
        form = ArtisanVaultUploadForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                self_supersede_and_create(
                    profile=profile,
                    product=product,
                    variation=variation,
                    form=form,
                    order_product=line,
                )
            except IntegrityError:
                # Race with a concurrent upload for the same order_product
                # from another tab. The partial unique constraint is the
                # guard; the correct recovery is to retry the supersession
                # once (the second call's select_for_update will see the
                # committed PENDING row and flip it to SUPERSEDED before
                # creating the new one). If the retry also fails
                # (three-way race, e.g. a third tab), the exception
                # propagates and the view returns 500 — acceptable
                # for a behaviour this rare; the constraint has still
                # protected the data.
                self_supersede_and_create(
                    profile=profile,
                    product=product,
                    variation=variation,
                    form=form,
                    order_product=line,
                )
            # Fetch the new PENDING row to schedule the admin notification.
            # Safe immediately after the helper returns: the second
            # partial unique constraint caps PENDING rows at one per
            # order_product, so .get() cannot race here.
            new_upload = ArtisanVaultUpload.objects.get(
                order_product=line, status="PENDING",
            )
            transaction.on_commit(
                lambda uid=new_upload.id:
                    send_vault_upload_pending_email_task.delay(str(uid))
            )
            messages.success(
                request,
                "已提交，等待管理員審核。｜Submitted for admin review.",
            )
            # Re-render the pending-custom-digital list so the card
            # picks up the new 待審核檔案 badge (see commit 5's
            # property on OrderProduct). The container id matches the
            # one in _orders_panel.html.
            pending_lines = (
                OrderProduct.objects
                .filter(fulfilled_by=profile, is_dispatched=False)
                .filter(
                    product__is_digital=True,
                    product__digital_fulfillment_type="CUSTOM",
                )
                .select_related("order", "product", "product_variation")
                .order_by("-order__created_at")
            )
            response = render(request, pending_partial, {
                "pending_custom_digital": pending_lines,
            })
            response["HX-Retarget"] = "#pending-custom-digital-container"
            response["HX-Trigger"] = json.dumps({
                "orderProductVaultUploadSuccess": True,
            })
            return response

        form_context["form"] = form
        return render(request, form_template, form_context)

    # GET
    form_context["form"] = ArtisanVaultUploadForm()
    return render(request, form_template, form_context)


@artisan_required
def dashboard_settlements(request):
    """
    Read-only list of settlement lines for the logged-in artisan.
    The net payable amount is only shown when is_finalised=True.
    """
    profile = request.user.creator_profile
    
    settlement_lines = (
        ArtisanSettlementLine.objects
        .filter(artisan=profile)
        .select_related('order')
        .order_by('-created_at')
    )

    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'settlements',
        'settlement_lines': settlement_lines,
        'page_title': 'Settlements｜結算',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_settlements_panel.html', context)
    return render(request, 'artisans/dashboard/settlements.html', context)


# ═══════════════════════════════════════════════════════════════════════════
# CUSTOMER ↔ ARTISAN MESSAGING — customer-side view (backlog 24, commit 2)
# ═══════════════════════════════════════════════════════════════════════════

def _customer_has_line_with(artisan, user):
    """
    True if `user` has at least one CUSTOM order line fulfilled by
    `artisan`.

    This is the member-only gate for the customer↔artisan thread.
    Guest orders carry Order.user=None (see orders/models.py), so a
    guest purchase never satisfies this filter — the customer must
    be a registered member. This is the "member-only boundary"
    recorded in the 2026-11-01 handoff §6 refinement.

    CUSTOM-only, not all-digital or all-orders: physical and INSTANT
    customers are directed to admin support instead, per the same
    handoff. The CUSTOM thread is for smoother delivery
    coordination on made-to-order work, not general enquiries.

    The returned value is used in two places:
      * customer_thread (GET) — 404 if False.
      * customer_thread_send (POST) — 404 if False.
    Both gates are deliberate; a stale tab cannot POST to a thread
    whose GET would now 404.
    """
    return OrderProduct.objects.filter(
        order__user=user,
        fulfilled_by=artisan,
        product__is_digital=True,
        product__digital_fulfillment_type="CUSTOM",
    ).exists()


@login_required(login_url="login")
def customer_thread(request, artisan_slug):
    """
    Customer-side view of an ArtisanChatMessage thread.

    Registered customers only. Reached from the artisan's public page
    "Ask this artisan" button and from the CUSTOM order-detail page —
    both entry points are wired in the template layer; the view is
    deliberately indifferent to which one was used.

    Renders the full container on a normal GET, the inner partial on
    HTMX. Mirrors the artisan-side dashboard_messages / messages.html
    split: container is the page shell, inner is what swaps into
    #customer-thread-main. See handoff §A7 for the pattern.
    """
    artisan = get_object_or_404(CreatorProfile, slug=artisan_slug, is_verified=True)

    if not _customer_has_line_with(artisan, request.user):
        raise Http404(
            "No CUSTOM order line connects you to this artisan."
        )

    # The dropdown in the composer lists this customer's CUSTOM order
    # lines with this artisan. The user's chosen line, when present in
    # ?order_product=<id>, is the "active" line for the header and the
    # prefilled composer. Absent means the composer opens on the
    # "Pre-purchase question (no specific order)" option.
    order_product_id = request.GET.get("order_product")
    active_line = None
    if order_product_id and str(order_product_id).isdigit():
        active_line = (
            OrderProduct.objects
            .filter(
                id=int(order_product_id),
                order__user=request.user,
                fulfilled_by=artisan,
                product__is_digital=True,
                product__digital_fulfillment_type="CUSTOM",
            )
            .select_related("order", "product", "product_variation")
            .first()
        )

    # The full thread between this customer and this artisan. Ordered
    # oldest-first by Meta.ordering on the model.
    messages_qs = (
        ArtisanChatMessage.objects
        .filter(artisan=artisan, customer=request.user)
        .select_related("sender", "order_product",
                        "order_product__product",
                        "order_product__product_variation")
    )

    # Flip incoming unread to read. Symmetric with the artisan side:
    # the customer is the reader here, so exclude the customer's own
    # outbound sends (those are the artisan's unread, not the
    # customer's). Per handoff §A2, the .exclude is on the *reader's*
    # side, not the message author's.
    messages_qs_unread_flip = (
        ArtisanChatMessage.objects
        .filter(artisan=artisan, customer=request.user, is_read=False)
        .exclude(sender=request.user)
    )
    if messages_qs_unread_flip.exists():
        messages_qs_unread_flip.update(is_read=True)

    # Re-read after the flip so the template sees post-flip state.
    # Same ordering as the pre-flip read; the flip only changes
    # is_read, not created_at, so the queryset can be re-evaluated.
    messages_qs = (
        ArtisanChatMessage.objects
        .filter(artisan=artisan, customer=request.user)
        .select_related("sender", "order_product",
                        "order_product__product",
                        "order_product__product_variation")
    )

    # All the customer's CUSTOM lines with this artisan, for the
    # composer dropdown.
    available_lines = (
        OrderProduct.objects
        .filter(
            order__user=request.user,
            fulfilled_by=artisan,
            product__is_digital=True,
            product__digital_fulfillment_type="CUSTOM",
        )
        .select_related("order", "product", "product_variation")
        .order_by("-order__ordered_at")
    )

    context = {
        "artisan": artisan,
        "active_line": active_line,
        "available_lines": available_lines,
        "chat_messages": messages_qs,
        "page_title": f"Talk to {artisan.display_name}｜與匠人對話",
        "is_modal": False,
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "artisans/customer_thread_inner.html",
            context,
        )
    return render(request, "artisans/customer_thread.html", context)


@login_required(login_url="login")
def customer_thread_partial(request, artisan_slug):
    artisan = get_object_or_404(CreatorProfile, slug=artisan_slug, is_verified=True)
    if not _customer_has_line_with(artisan, request.user):
        raise Http404("No CUSTOM order line connects you to this artisan.")

    order_product_id = request.GET.get("order_product")
    active_line = None
    if order_product_id and str(order_product_id).isdigit():
        active_line = OrderProduct.objects.filter(
            id=int(order_product_id), order__user=request.user, fulfilled_by=artisan,
            product__is_digital=True, product__digital_fulfillment_type="CUSTOM"
        ).select_related("order", "product", "product_variation").first()

    # Flip unread to read FOR THIS LINE ONLY
    if active_line:
        ArtisanChatMessage.objects.filter(
            artisan=artisan, customer=request.user, order_product=active_line, is_read=False,
        ).exclude(sender=request.user).update(is_read=True)

    # Load messages FOR THIS LINE ONLY
    messages_qs = (
        ArtisanChatMessage.objects
        .filter(artisan=artisan, customer=request.user)
        .filter(Q(order_product=active_line) | Q(order_product__isnull=True))
        .select_related("sender", "order_product", "order_product__product", "order_product__product_variation")
        .order_by("created_at")
    )

    available_lines = (
        OrderProduct.objects
        .filter(
            order__user=request.user,
            fulfilled_by=artisan,
            product__is_digital=True,
            product__digital_fulfillment_type="CUSTOM",
        )
        .select_related("order", "product", "product_variation")
        .order_by("-order__ordered_at")
    )

    context = {
        "artisan": artisan,
        "active_line": active_line,
        "available_lines": available_lines,
        "chat_messages": messages_qs,
        "is_modal": True,
    }
    return render(
        request, "artisans/customer_thread_inner.html", context,
    )


@login_required(login_url="login")
@require_POST
def customer_thread_send(request, artisan_slug):
    """
    Create a customer-authored ArtisanChatMessage.

    Gates:
      * Login required.
      * The customer must have at least one CUSTOM line with this
        artisan (same gate as customer_thread GET, so a stale form
        from a tab whose underlying order was deleted cannot POST).
      * If order_product_id is present in the POST body, it must be
        one of *this* customer's CUSTOM lines with *this* artisan.
        A forged POST pointing at another customer's order line is
        rejected with 404 (not 403 — 404 does not leak the existence
        of the line).

    Redirects back to the thread. No WebSocket, no email — the
    thread is reloaded, the artisan sees the message on their next
    dashboard_messages visit (or via the sidebar badge count, which
    the context processor recomputes per request).
    """
    artisan = get_object_or_404(CreatorProfile, slug=artisan_slug, is_verified=True)

    if not _customer_has_line_with(artisan, request.user):
        raise Http404(
            "No CUSTOM order line connects you to this artisan."
        )

    content = (request.POST.get("content") or "").strip()
    image = request.FILES.get("image")

    if not content and not image:
        messages.error(
            request,
            "Message cannot be empty.｜訊息不得為空。",
        )
        return redirect(
            f"{reverse('customer_thread', kwargs={'artisan_slug': artisan.slug})}"
        )

    order_product_id = request.POST.get("order_product_id", "").strip()
    linked_line = None
    if order_product_id and order_product_id.isdigit():
        linked_line = (
            OrderProduct.objects
            .filter(
                id=int(order_product_id),
                order__user=request.user,
                fulfilled_by=artisan,
                product__is_digital=True,
                product__digital_fulfillment_type="CUSTOM",
            )
            .first()
        )
        if linked_line is None:
            raise Http404(
                "Order line not found for this customer."
            )

    try:
        ArtisanChatMessage.objects.create(
            artisan=artisan,
            customer=request.user,
            sender=request.user,
            content=content,
            image=image,
            order_product=linked_line,
            is_read=False,
        )
    except ValidationError:
        messages.error(
            request,
            "The attached file is not a readable image. "
            "Your message was not sent. "
            "｜所附加的檔案不是可讀取的圖片，訊息未發送。",
        )
        redirect_url = (
            f"{reverse('customer_thread', kwargs={'artisan_slug': artisan.slug})}"
            f"?order_product={linked_line.id}"
            if linked_line
            else f"{reverse('customer_thread', kwargs={'artisan_slug': artisan.slug})}"
        )
        return redirect(redirect_url)

    redirect_url = (
        f"{reverse('customer_thread', kwargs={'artisan_slug': artisan.slug})}"
        f"?order_product={linked_line.id}"
        if linked_line
        else f"{reverse('customer_thread', kwargs={'artisan_slug': artisan.slug})}"
    )

    if request.headers.get("HX-Request"):
        # Re-fetch data to render the partial
        messages_qs = (
            ArtisanChatMessage.objects
            .filter(artisan=artisan, customer=request.user, order_product=linked_line) # 🌟 ADD THIS FILTER
            .select_related("sender", "order_product", "order_product__product", "order_product__product_variation")
            .order_by("created_at")
        )
        available_lines = (
            OrderProduct.objects
            .filter(order__user=request.user, fulfilled_by=artisan, product__is_digital=True, product__digital_fulfillment_type="CUSTOM")
            .select_related("order", "product", "product_variation")
            .order_by("-order__ordered_at")
        )
        return render(request, "artisans/customer_thread_inner.html", {
            "artisan": artisan,
            "active_line": linked_line,
            "available_lines": available_lines,
            "chat_messages": messages_qs,
            "is_modal": True,
        })

    return redirect(redirect_url)


@login_required(login_url="login")
@require_POST
def escalate_frontline_thread(request):
    """
    Customer or artisan requests platform involvement in a
    customer↔artisan FrontlineThread. Commit 3d, backlog 34.

    Three callers, distinguished by what they POST:

      * Customer → POST {thread_id}. The customer is only ever on
        the customer side of a thread, so thread_id is sufficient
        and unambiguous. Verified by
        thread.customer_id == request.user.id.

      * Artisan → POST {customer_id}. The artisan's Messages panel
        is *customer-scoped*, not line-scoped (see
        handoff_2026-11-02 §F1: "the artisan dashboard's tab strip
        is the artisan's own view of the two channels they
        participate in; it does not enumerate per-line threads").
        A single customer may therefore have more than one
        FrontlineThread with this artisan — one per CUSTOM order
        line, per F3. This view resolves the ambiguity by
        escalating every non-settled thread between the artisan
        and the customer. Already-escalated threads are no-ops
        (FrontlineThread.escalate is idempotent), so retries are
        safe.

      * Anyone else → 404. The gate is "you are the customer on
        this thread" or "you are the artisan's user on the
        resolved thread(s)". We deliberately return 404, not 403,
        so an out-of-band attacker who guesses a thread_id or
        customer_id cannot distinguish "exists but not mine" from
        "does not exist."

    Escalation is a thread-state flip, not a message and not a
    per-message action — see handoff_2026-11-02 §F5 and §F6. The
    ArtisanAdminMessage.source_chat_message FK exists for a
    different feature (per-message escalation) and is deliberately
    not written here.

    Response branches:
      * Customer caller → redirect to customer_thread, preserving
        their line selection via ?order_product=<line>.
      * Artisan caller  → redirect to a_dashboard_messages with
        ?customer=<id> preserved.
    Both use messages.success so the flash appears in the redirect
    target's alerts wrapper.
    """
    from creators.models import FrontlineThread

    thread_id = (request.POST.get("thread_id") or "").strip()
    customer_id = (request.POST.get("customer_id") or "").strip()

    # ── Customer path ──
    if thread_id and thread_id.isdigit():
        thread = get_object_or_404(FrontlineThread, id=int(thread_id))

        if thread.customer_id != request.user.id:
            raise Http404("Not a participant on this thread.")

        already = thread.escalated_at is not None
        thread.escalate(by=request.user)
        
        if not already:
            from creators.tasks import send_frontline_escalation_email_task
            from django.db import transaction
            transaction.on_commit(lambda tid=thread.id: send_frontline_escalation_email_task.delay(tid))

        if already:
            messages.info(
                request,
                "Platform involvement was already requested for this "
                "thread.｜此對話已申請平台介入。",
            )
        else:
            messages.success(
                request,
                "Platform involvement requested. An admin will be "
                "able to join this conversation.｜已申請平台介入，"
                "管理員將可加入此對話。",
            )

        # 👇 CHANGE THE RETURN HERE
        if request.headers.get("HX-Request"):
            # Re-fetch the data needed for the partial
            messages_qs = ArtisanChatMessage.objects.filter(
                artisan=thread.artisan, customer=request.user
            ).filter(Q(order_product=thread.order_product) | Q(order_product__isnull=True)).select_related("sender", "order_product", "order_product__product", "order_product__product_variation").order_by("created_at")
            
            available_lines = OrderProduct.objects.filter(
                order__user=request.user, fulfilled_by=thread.artisan, product__is_digital=True, product__digital_fulfillment_type="CUSTOM"
            ).select_related("order", "product", "product_variation").order_by("-order__ordered_at")

            return render(request, "artisans/customer_thread_inner.html", {
                "artisan": thread.artisan,
                "active_line": thread.order_product,  # Set active line so escalate UI updates
                "available_lines": available_lines,
                "chat_messages": messages_qs,
                "is_modal": True,
            })

        # Fallback for non-HTMX (traditional form submit)
        redirect_url = f"{reverse('customer_thread', kwargs={'artisan_slug': thread.artisan.slug})}"
        if thread.order_product_id:
            redirect_url += f"?order_product={thread.order_product_id}"
        return redirect(redirect_url)

    # ── Artisan path ──
    if customer_id and customer_id.isdigit():
        profile = getattr(request.user, "creator_profile", None)
        if profile is None:
            raise Http404("No artisan profile on this account.")

        customer = get_object_or_404(Account, id=int(customer_id))

        threads = list(
            FrontlineThread.objects.filter(
                artisan=profile,
                customer=customer,
                settled_at__isnull=True,
            )
        )
        if not threads:
            raise Http404("No threads between this artisan and customer.")

        newly_escalated = 0
        for t in threads:
            if t.escalated_at is None:
                t.escalate(by=request.user)
                newly_escalated += 1

        if newly_escalated > 0:
            from creators.tasks import send_frontline_escalation_email_task
            from django.db import transaction
            # Just notify the admin once for the whole batch
            first_escalated = next((t for t in threads if t.escalated_at is not None), None)
            if first_escalated:
                transaction.on_commit(lambda tid=first_escalated.id: send_frontline_escalation_email_task.delay(tid))

        if newly_escalated:
            messages.success(
                request,
                f"Platform involvement requested for {newly_escalated} "
                f"thread{'s' if newly_escalated != 1 else ''} with "
                f"{customer.username}.｜已為與 {customer.username} 的 "
                f"{newly_escalated} 個對話申請平台介入。",
            )
        else:
            messages.info(
                request,
                "Platform involvement was already requested for all "
                "active threads with this customer.｜與此買家的所有"
                "進行中對話均已申請平台介入。",
            )

        # 👇 CHANGE THE RETURN HERE
        if request.headers.get("HX-Request"):
            # Re-fetch the data for the artisan chat section
            active_customer = customer
            active_line = OrderProduct.objects.filter(
                order__user=customer, fulfilled_by=profile, product__is_digital=True, product__digital_fulfillment_type="CUSTOM"
            ).first() # Just grab the first one to update the UI

            active_messages = (
                ArtisanChatMessage.objects
                .filter(artisan=profile, customer=active_customer)
                .filter(Q(order_product=active_line) | Q(order_product__isnull=True))
                .select_related("sender")
                .order_by("created_at")
            )

            return render(request, "artisans/dashboard/partials/_artisan_chat_section.html", {
                "active_customer": active_customer,
                "active_line": active_line,
                "active_messages": active_messages,
            })

        return redirect(
            f"{reverse('a_dashboard_messages')}?customer={customer.id}"
        )

    # Neither customer_id nor thread_id supplied → 400. A POST with
    # no identifying payload is a client bug, not an authorization
    # failure.
    logger.warning(f"Escalate view called with no valid ID. POST data: {request.POST.dict()}")
    return HttpResponse("Missing thread_id or customer_id", status=400)


@artisan_required
def dashboard_faq(request):
    """常見問題（靜態頁面，無資料表）。HTMX 只交換面板內容。"""
    context = artisan_dashboard_context(request)
    context.update({
        'active_section': 'faq',
        'page_title': 'FAQ｜常見問題',
    })

    if request.headers.get('HX-Request'):
        return render(request, 'artisans/dashboard/partials/_faq_panel.html', context)
    return render(request, 'artisans/dashboard/faq.html', context)
