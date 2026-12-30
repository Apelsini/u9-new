from django.templatetags.static import static
from django.urls import NoReverseMatch, reverse

from .navigation import TOOLS


def _tool_url(tool):
    if tool.get("url_name"):
        try:
            return reverse(tool["url_name"]) + tool.get("anchor", "")
        except NoReverseMatch:
            pass
    return reverse("polls:tool", args=[tool["slug"]])


def desk(request):
    """Menu, desk panels and gear menu shared by every template."""
    match = getattr(request, "resolver_match", None)
    current_view = match.view_name if match else ""
    current_slug = (match.kwargs or {}).get("slug") if match else None

    tools = []
    for tool in TOOLS:
        item = dict(tool)
        item["url"] = _tool_url(tool)
        item["image_url"] = static(tool["image"])
        item["panel_index"] = str(int(tool["index"]))
        item["badge"] = "Live" if tool["status"] == "live" else "under development"
        item["cta"] = "Open tool" if tool["status"] == "live" else "Peek inside"
        item["active"] = current_view in tool.get("views", []) or (
            current_view == "polls:tool" and current_slug == tool["slug"]
        )
        tools.append(item)

    context = {"tools_menu": tools, "admin_menu": [], "user_profile_url": ""}

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        profile = getattr(user, "profile", None)
        if profile is not None:
            context["user_profile_url"] = reverse("auth:profile", args=[profile.pk])
        if user.is_staff:
            admin_items = []
            for label, hint, url_name in (
                ("Admin panel", "Django admin with every model behind gears", "admin:index"),
                ("Users & roles", "Open profiles and grant Customer status", "auth:users"),
            ):
                try:
                    admin_items.append({
                        "label": label,
                        "hint": hint,
                        "url": reverse(url_name),
                        "icon": "settings",
                    })
                except NoReverseMatch:
                    continue
            context["admin_menu"] = admin_items
    return context
