# carts/templatetags/cart_extras.py
"""
Small template filters for the cart page.

lookup exists so cart_item_row.html can ask a dict-by-pk for the
current line's participation without changing the loop shape:

    {% for item in cart_items %}
        ... participation=cart_line_participation|lookup:item.pk ...
    {% endfor %}

Do not replace this with a view-side list of (item, participation)
tuples — that would force every `item.X` in cart_item_row.html to
become a tuple-unpack, touching every line in the partial for a
change that is only needed in one place.
"""
from django import template

register = template.Library()


@register.filter
def lookup(d, key):
    """Safe dict.get for templates. Returns None if d is falsy or key is missing."""
    if not d:
        return None
    try:
        return d.get(key)
    except AttributeError:
        return None