"""Small, theme-aware refinements to the native Adwaita workbench."""
from .gtk_support import Gtk

STYLE = b"""
.ordverk-sidebar { background: alpha(currentColor, 0.035); }
.ordverk-list, .ordverk-list > row { background: transparent; }
.ordverk-list > row { border-radius: 10px; margin: 2px 0; }
.ordverk-list > row:hover { background: alpha(currentColor, 0.06); }
.ordverk-list > row:selected {
  background: alpha(@accent_bg_color, 0.15);
  box-shadow: inset 3px 0 @accent_bg_color;
  color: @window_fg_color;
}
.ordverk-editor textview { font-size: 1.12em; }
.ordverk-source, .ordverk-source text, .ordverk-entry textview, .ordverk-entry text { background: transparent; }
.ordverk-entry { border-radius: 12px; }
.ordverk-entry:focus-within { outline: 2px solid @accent_bg_color; outline-offset: 1px; }
.ordverk-badge { border-radius: 18px; padding: 4px 10px; background: alpha(currentColor, 0.09); }
.ordverk-suggestion { padding: 12px; }
.ordverk-meter trough, .ordverk-meter progress { min-height: 7px; border-radius: 10px; }
.ordverk-meter text { font-weight: bold; color: @window_fg_color; }
"""

_provider = None


def install_style(display):
    global _provider
    if _provider is None:
        _provider = Gtk.CssProvider()
        _provider.load_from_data(STYLE)
        Gtk.StyleContext.add_provider_for_display(display, _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def status_style(widget, status):
    for name in ("success", "warning", "accent"):
        widget.remove_css_class(name)
    widget.add_css_class({"Granskad": "success", "Oöversatt": "warning"}.get(status, "accent"))
