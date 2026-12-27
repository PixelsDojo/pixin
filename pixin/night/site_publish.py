"""Wiki publish after a draft is saved: off / 1-tap Telegram approval / auto. Standard library only.
The chat tools still cannot publish. This module is used by the night service and Telegram buttons."""
import json

from . import facts as facts_mod

SITE = facts_mod.SITE
MODES = ("off", "approval", "auto")


def settings(door):
    """Site publish settings. Missing route or a bad answer -> off (drafts only)."""
    if not door or not hasattr(door, "get_settings"):
        return {"publish_mode": "off"}
    try:
        got = door.get_settings() or {}
    except Exception:
        return {"publish_mode": "off"}
    if not isinstance(got, dict):
        return {"publish_mode": "off"}
    mode = got.get("publish_mode")
    if mode not in MODES:
        got = dict(got)
        got["publish_mode"] = "off"
    return got


def mode_of(door):
    return settings(door).get("publish_mode") or "off"


def keyboard(draft_id):
    """1-tap Publish / Keep as draft. callback_data stays under Telegram's 64-byte limit."""
    n = int(draft_id)
    return {"inline_keyboard": [[
        {"text": "Publish to site", "callback_data": "p:%d" % n},
        {"text": "Keep as draft", "callback_data": "d:%d" % n},
    ]]}


def live_url(published, slug=""):
    url = str((published or {}).get("url") or "").strip()
    if url.startswith("http"):
        return url
    if url.startswith("/"):
        return SITE + url
    slug = slug or (published or {}).get("slug") or ""
    return "%s/pages/%s" % (SITE, slug) if slug else ""


def remember(store, draft_id, info):
    store.put("wiki_pub_%d" % int(draft_id), json.dumps(info))


def recalled(store, draft_id):
    raw = store.get("wiki_pub_%d" % int(draft_id))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def fail_text(err):
    status = getattr(err, "status", None)
    if status == 403:
        return "The site did not allow publishing just now. The page stays a draft. You can publish it in /admin/pixin."
    if status == 404:
        return "The site could not find that draft. Nothing was published."
    if status == 429:
        return "Today's publish limit is reached. The page stays a draft. Try again tomorrow, or publish it in /admin/pixin."
    return "The site could not publish that draft just now. It stays a draft. Try again in a few minutes."


def publish(door, draft_id, approved_by="telegram"):
    """-> (ok, result_or_error_text, result_dict_or_None)"""
    if not door or not hasattr(door, "publish_draft"):
        return False, "The wiki door is not set up, so nothing was published.", None
    try:
        res = door.publish_draft(int(draft_id), approved_by=approved_by)
    except Exception as err:
        return False, fail_text(err), None
    if not isinstance(res, dict) or not res.get("ok"):
        return False, "The site could not publish that draft just now. It stays a draft. Try again in a few minutes.", None
    return True, "", res


def after_draft(door, store, draft, extra=None):
    """After a wiki draft is saved. -> {mode, published, url, markup, note, result}

    extra: optional dict stored with the draft (article_id, item_id, title, slug, edit_url).
    """
    extra = dict(extra or {})
    draft_id = draft.get("id")
    slug = draft.get("slug") or extra.get("slug") or ""
    edit_url = extra.get("edit_url") or (SITE + (draft.get("admin_edit_path") or "/admin"))
    public = extra.get("public_url") or ("%s/pages/%s" % (SITE, slug) if slug else "")
    info = {"id": draft_id, "slug": slug, "edit_url": edit_url, "public_url": public, "status": "draft"}
    info.update({k: extra[k] for k in extra if k not in info})
    mode = mode_of(door)
    out = {"mode": mode, "published": False, "url": public, "markup": None, "note": "", "result": None, "info": info}
    if draft_id is None:
        out["note"] = "Saved as a wiki draft (nobody can see it yet)."
        return out
    remember(store, draft_id, info)
    if mode == "auto":
        ok, why, res = publish(door, draft_id, approved_by="auto")
        if ok:
            url = live_url(res, slug)
            info.update({"status": "published", "public_url": url, "published": res})
            remember(store, draft_id, info)
            out.update({"published": True, "url": url, "result": res, "info": info,
                        "note": "Published ✅ %s\nYou can Unpublish anytime in /admin/pixin." % url})
            return out
        out["note"] = "Saved as a wiki draft. Auto-publish did not go through: %s" % why
        out["markup"] = keyboard(draft_id)
        return out
    if mode == "approval":
        out["markup"] = keyboard(draft_id)
        out["note"] = "Saved as a wiki draft (nobody can see it yet). Open it in the editor: %s\nTap Publish to site to make it public, or Keep as draft." % edit_url
        return out
    out["note"] = "Saved as a wiki draft (nobody can see it yet): %s. When you like it, publish it in the admin page." % (slug or draft_id)
    return out


def tap_publish(door, store, draft_id):
    info = recalled(store, draft_id) or {"id": int(draft_id)}
    if info.get("status") == "published" and info.get("public_url"):
        return True, "Already live: %s" % info["public_url"], info
    ok, why, res = publish(door, draft_id, approved_by="telegram")
    if not ok:
        return False, why, info
    url = live_url(res, info.get("slug") or "")
    info.update({"status": "published", "public_url": url, "published": res, "id": int(draft_id)})
    remember(store, draft_id, info)
    return True, "Published ✅ It is live: %s\nYou can Unpublish anytime in /admin/pixin." % url, info


def tap_keep(store, draft_id):
    info = recalled(store, draft_id) or {"id": int(draft_id), "status": "draft"}
    if info.get("status") == "published":
        return "That page is already live: %s" % (info.get("public_url") or "")
    info["status"] = "draft"
    remember(store, draft_id, info)
    return "Kept as a draft. Nobody can see it yet."
