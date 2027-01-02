"""Single source of truth for the desk menu.

Every tool shown in the header tray, on the home-page desk and in the footer
comes from TOOLS below. To plug in a new function, append one dict:

    {
        "slug": "newtool",              # URL key for /tools/newtool/
        "index": "10",                  # shown on the desk panel badge
        "name": "New Tool",             # full title
        "menu": "New",                  # short label in the tray
        "icon": "scissors",             # id of a sprite symbol in polls/nav.html
        "tone": "red",                  # red | blue | yellow
        "size": "pad",                  # "feature" = big panel, "pad" = small
        "status": "workshop",           # live | workshop
        "url_name": None,               # reverse name of the real page, if any
        "anchor": "",
        "views": [],                    # view names that highlight this tool
        "image": "desk/img/tool-....webp",
        "tilt": -0.8,                   # card rotation in degrees
        "tape": -2,                     # tape strip rotation in degrees
        "tagline": "...",
        "description": "...",
        "features": ["...", "...", "..."],
        "mock": "polls/tools/_mock_....html",   # preview panel for upcoming tools
    }

The tray reserves a dashed "+" slot for the next entry, so new tools fit
without touching base.html or the menu markup.
"""

TOOLS = [
    {
        "slug": "shortener",
        "index": "01",
        "name": "Link Shortener",
        "menu": "Shortener",
        "icon": "scissors",
        "tone": "red",
        "size": "feature",
        "status": "live",
        "url_name": "polls:index",
        "anchor": "#shortener",
        "views": [
            "polls:index", "polls:new", "polls:detail", "polls:update",
            "polls:results", "polls:delete", "polls:short",
        ],
        "image": "desk/img/tool-scissors.webp",
        "tilt": -1.1,
        "tape": -3,
        "tagline": "Long URLs, trimmed in one snip.",
        "description": (
            "Registered users get 4-character codes like u9.by/aBc7, QR codes, "
            "click statistics and embeddable counters. Every redirect is logged "
            "with time, browser, OS and country."
        ),
        "features": [
            "4-5 character readable links (a-z, A-Z, 2-9)",
            "QR code, snapshot widget and click counter for every link",
            "Premiere and deprecation dates for time-limited campaigns",
        ],
        "mock": None,
    },
    {
        "slug": "webcheck",
        "index": "02",
        "name": "Web Checker",
        "menu": "Webchecker",
        "icon": "ruler",
        "tone": "blue",
        "size": "pad",
        "status": "live",
        "url_name": "polls:webchecker",
        "anchor": "",
        "views": [
            "polls:webchecker", "polls:webcheckeradd", "polls:webcheckereditdelete",
        ],
        "image": "desk/img/tool-ruler.webp",
        "tilt": 0.9,
        "tape": 2,
        "tagline": "A ruler for your uptime.",
        "description": (
            "U9 pings the websites you list on a schedule and notifies you by "
            "email or Telegram when the response code matches the classes you watch."
        ),
        "features": [
            "Checks from every 15 minutes to once a week",
            "Notify on 1xx, 2xx, 3xx, 4xx and 5xx code classes",
            "Cron log and server clock right on the page",
        ],
        "mock": None,
    },
    {
        "slug": "fileshare",
        "index": "03",
        "name": "File Sharing",
        "menu": "Filesharer",
        "icon": "paperclip",
        "tone": "yellow",
        "size": "pad",
        "status": "live",
        "url_name": "polls:fileshare",
        "anchor": "",
        "views": [
            "polls:fileshare", "polls:fileshare_toggle", "polls:fileshare_delete",
        ],
        "image": "desk/img/tool-paperclip.webp",
        "tilt": -0.7,
        "tape": -2,
        "tagline": "Papers clipped together, ready to pass.",
        "description": (
            "Drop a file on the desk and pass on a short u9.by/3/... link. Files "
            "sit in your own folder for 48 hours, then delete themselves - unless "
            "you switch auto-deletion off. A paperclip, not a platform."
        ),
        "features": [
            "Short links like u9.by/3/... unique to every file",
            "48-hour auto-delete with a per-file switch to turn it off",
            "Download counter and IP log for every file",
        ],
        "mock": None,
    },
    {
        "slug": "notifier",
        "index": "04",
        "name": "Notifier",
        "menu": "Notifier",
        "icon": "sticky-note",
        "tone": "red",
        "size": "pad",
        "status": "workshop",
        "url_name": None,
        "anchor": "",
        "views": [],
        "image": "desk/img/tool-postit.webp",
        "tilt": 0.8,
        "tape": 3,
        "tagline": "Sticky notes that find you.",
        "description": (
            "Send notifications to your own devices: an Android home-screen "
            "widget, a Telegram bot and two email channels per profile."
        ),
        "features": [
            "Android home-screen sticker widget",
            "Telegram bot and two email channels per profile",
            "API calls wrapped into a simple short link",
        ],
        "mock": "polls/tools/_mock_notifier.html",
    },
    {
        "slug": "torrent",
        "index": "05",
        "name": "Torrent Client",
        "menu": "Torrent",
        "icon": "download",
        "tone": "blue",
        "size": "feature",
        "status": "live",
        "url_name": "polls:torrent",
        "anchor": "",
        "views": [
            "polls:torrent", "polls:torrent_upload", "polls:torrent_status",
            "polls:torrent_toggle", "polls:torrent_move", "polls:torrent_retry",
            "polls:torrent_delete", "polls:torrent_file",
            "polls:torrent_media_play", "polls:torrent_media_stream", "polls:torrent_media_convert",
        ],
        "image": "desk/img/tool-paperclip.webp",
        "tilt": -0.9,
        "tape": -3,
        "tagline": "A private, one-at-a-time download queue.",
        "description": (
            "Queue .torrent files for sequential server-side downloads, then play "
            "audio/video in the browser or download each file individually."
        ),
        "features": [
            "One active download globally; reorder your own queue",
            "Pause, resume, retry, and live transfer progress",
            "Private media playback and 48-hour delivery archives",
        ],
        "mock": None,
    },
    {
        "slug": "restore",
        "index": "06",
        "name": "Photo Restorer",
        "menu": "PhotoRestore",
        "icon": "brush",
        "tone": "yellow",
        "size": "pad",
        "status": "live",
        "url_name": "polls:restore",
        "anchor": "",
        "views": [
            "polls:restore", "polls:restore_upload", "polls:restore_status",
            "polls:restore_run", "polls:restore_file", "polls:restore_delete",
        ],
        "image": "desk/img/tool-brush.webp",
        "tilt": 0.6,
        "tape": 2,
        "tagline": "A brush for tired photographs.",
        "description": (
            "Bring old scans back: AI colorize, denoise and upscale, with a quick "
            "preview before the full-size pass."
        ),
        "features": [
            "Colorize black-and-white photos (DDColor)",
            "Denoise scans, print dots and JPEG artefacts (SCUNet)",
            "AI 2x and 4x upscale (Real-ESRGAN)",
        ],
        "mock": None,
    },
    {
        "slug": "calcbuilder",
        "index": "07",
        "name": "Calc Builder",
        "menu": "Webcalc",
        "icon": "calculator",
        "tone": "red",
        "size": "pad",
        "status": "workshop",
        "url_name": None,
        "anchor": "",
        "views": [],
        "image": "desk/img/tool-calculator.webp",
        "tilt": -0.8,
        "tape": -2,
        "tagline": "Count on it, then ship it.",
        "description": (
            "Build a web calculator for your site without code: pick fields, "
            "set prices, paste one embed snippet."
        ),
        "features": [
            "Pricing fields, toggles and formulas",
            "One embed snippet for any site",
            "Works on mobile out of the box",
        ],
        "mock": "polls/tools/_mock_calcbuilder.html",
    },
    {
        "slug": "translator",
        "index": "08",
        "name": "Translator",
        "menu": "Translator",
        "icon": "stapler",
        "tone": "blue",
        "size": "pad",
        "status": "live",
        "url_name": "polls:translator",
        "anchor": "",
        "views": [
            "polls:translator", "polls:translator_text", "polls:translator_upload",
            "polls:translator_status", "polls:translator_delete",
            "polls:translator_website",
        ],
        "image": "desk/img/tool-stapler.webp",
        "tilt": 0.7,
        "tape": 3,
        "tagline": "Staple pages together in two languages.",
        "description": (
            "Translate text, whole documents and websites, keeping the layout of the "
            "pages you feed it."
        ),
        "features": [
            "English and Russian, detected automatically",
            "Live text translation while you type",
            "Word, Excel, PowerPoint and PDF keep their layout",
            "Websites open translated behind a shareable link",
        ],
        "mock": "polls/tools/_mock_translator.html",
    },
    {
        "slug": "vpn",
        "index": "09",
        "name": "VPN",
        "menu": "VPN",
        "icon": "eraser",
        "tone": "yellow",
        "size": "pad",
        "status": "live",
        "url_name": "polls:vpn",
        "anchor": "",
        "views": ["polls:vpn", "polls:vpn_config", "polls:vpn_rotate"],
        "image": "desk/img/tool-eraser.webp",
        "tilt": -0.6,
        "tape": -2,
        "tagline": "Rub out the wrong eyes.",
        "description": (
            "A personal encrypted tunnel through u9.by: scan one QR code and "
            "your phone or computer browses through the U9 server."
        ),
        "features": [
            "A personal key for every account",
            "Works in v2rayN, v2rayNG, Hiddify and Streisand",
            "Rides on the site's own HTTPS, no extra ports",
        ],
        "mock": "polls/tools/_mock_vpn.html",
    },
]

TOOLS_BY_SLUG = {tool["slug"]: tool for tool in TOOLS}
