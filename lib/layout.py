"""Measured, non-destructive layout for editable scientific SVG charts.

This module deliberately knows nothing about source parsing or scientific mapping.  It
only measures display strings and computes geometry.  fontTools is an optional
accelerator; the fallback is intentionally conservative so a missing font library can
never make a figure unrenderable.
"""

import math
import re
import unicodedata

from .util import quote_cell


_FONT_ADVANCE_CACHE = {}
_MAX_EXTENT = 12000.0


def _number(value, default):
    try:
        result = float(value)
        return result if math.isfinite(result) else float(default)
    except (TypeError, ValueError):
        return float(default)


def _axis_label(label, unit):
    label = quote_cell(label)
    if unit and quote_cell(unit) not in label:
        return "%s (%s)" % (label, unit)
    return label


def _font_advances(font_info):
    key = (font_info or {}).get("file")
    if key in _FONT_ADVANCE_CACHE:
        return _FONT_ADVANCE_CACHE[key]
    advances = None
    if key:
        try:
            from fontTools.ttLib import TTFont
            try:
                font = TTFont(key, fontNumber=0, lazy=True)
            except TypeError:
                font = TTFont(key, lazy=True)
            units = float(font["head"].unitsPerEm)
            advances = {
                codepoint: font["hmtx"].metrics[glyph][0] / units
                for codepoint, glyph in font.getBestCmap().items()
            }
            font.close()
        except Exception:
            # Font measurement is an estimate, not a scientific validity check.
            advances = None
    _FONT_ADVANCE_CACHE[key] = advances
    return advances


class TextMeasurer:
    """Measure and wrap text without requiring fontTools or a network resource."""

    def __init__(self, font_info=None):
        self.font_info = font_info or {}
        self.advances = _font_advances(self.font_info)
        self.method = "fontTools_hmtx" if self.advances is not None else "conservative_unicode_estimate"

    @staticmethod
    def _fallback_character(character):
        if character in "\r\n":
            return 0.0
        if character == "\t":
            return 2.4
        if unicodedata.combining(character):
            return 0.0
        if unicodedata.east_asian_width(character) in {"W", "F"}:
            return 1.06
        if character.isspace():
            return 0.38
        category = unicodedata.category(character)
        if category.startswith("C"):
            return 0.65
        if character in "iljI.,'`:;!|[](){}":
            return 0.38
        if character in "mwMW@#%&":
            return 0.88
        if character.isupper():
            return 0.70
        if character.isdigit():
            return 0.62
        # Unknown fallback glyphs are assumed wider than typical Latin glyphs.
        return 0.61 if character.isalpha() else 0.72

    def character_width(self, character, size):
        fallback = self._fallback_character(character)
        if self.advances is None:
            return fallback * size
        advance = self.advances.get(ord(character))
        if advance is None:
            return fallback * size
        # Keep a small allowance for fallback-font substitution even with hmtx.
        return max(float(advance), fallback * 0.72) * size

    def width(self, value, size=14):
        size = max(1.0, _number(size, 14))
        value = quote_cell(value)
        if not value:
            return 0.0
        # Trailing safety padding covers rasterizer/hinting differences.  It is not
        # used to alter any scientific label or value.
        raw = sum(self.character_width(character, size) for character in value)
        padding = max(2.0, size * 0.14) if self.advances is None else max(1.2, size * 0.09)
        return raw * (1.025 if self.advances is None else 1.01) + padding

    @staticmethod
    def line_height(size):
        return max(12.0, _number(size, 14) * 1.28 + 2.0)

    def wrap(self, value, max_width, size=14):
        """Whitespace-preserving greedy wrap with long-token and CJK splitting.

        No non-newline character is discarded.  Whitespace is retained in the tspans
        and the complete original string is also emitted by the renderer.
        """
        value = quote_cell(value)
        max_width = max(1.0, _number(max_width, 1))
        if value == "":
            return [""]
        tokens = re.findall(r"\r\n|\r|\n|[^\S\r\n]+|[^\s]+", value)
        lines, current = [], ""

        def split_oversize(text_value):
            remaining = text_value
            pieces = []
            while remaining and self.width(remaining, size) > max_width:
                low, high = 1, len(remaining)
                best = 1
                while low <= high:
                    middle = (low + high) // 2
                    if self.width(remaining[:middle], size) <= max_width:
                        best = middle
                        low = middle + 1
                    else:
                        high = middle - 1
                pieces.append(remaining[:best])
                remaining = remaining[best:]
            if remaining or not pieces:
                pieces.append(remaining)
            return pieces

        for token in tokens:
            if token in {"\n", "\r", "\r\n"}:
                lines.append(current)
                current = ""
                continue
            candidate = current + token
            if current and self.width(candidate, size) > max_width:
                lines.append(current)
                current = ""
            pieces = split_oversize(current + token)
            lines.extend(pieces[:-1])
            current = pieces[-1]
        lines.append(current)
        # A terminal newline denotes a real final empty line; all other lines are
        # retained exactly, including leading/trailing spaces.
        return lines

    def bounds(self, x, y, lines, size=14, anchor="start", rotation=0):
        if isinstance(lines, str):
            lines = [lines]
        lines = list(lines) or [""]
        size = max(1.0, _number(size, 14))
        line_height = self.line_height(size)
        angle = math.radians(_number(rotation, 0))
        cosine, sine = math.cos(angle), math.sin(angle)
        points = []
        for index, line in enumerate(lines):
            baseline = y + index * line_height
            width = self.width(line, size)
            if anchor == "middle":
                left = x - width / 2.0
            elif anchor == "end":
                left = x - width
            else:
                left = x
            right = left + width
            top = baseline - size
            bottom = baseline + size * 0.30
            for px, py in ((left, top), (right, top), (right, bottom), (left, bottom)):
                dx, dy = px - x, py - y
                points.append((x + dx * cosine - dy * sine, y + dx * sine + dy * cosine))
        if not points:
            return {"left": x, "top": y, "right": x, "bottom": y, "width": 0.0, "height": 0.0}
        left = min(point[0] for point in points)
        right = max(point[0] for point in points)
        top = min(point[1] for point in points)
        bottom = max(point[1] for point in points)
        return {"left": left, "top": top, "right": right, "bottom": bottom,
                "width": right - left, "height": bottom - top}

    def block(self, value, max_width, size, x, y, anchor="start", rotation=0,
              wrap=True, lines=None):
        full = quote_cell(value)
        if lines is None:
            lines = self.wrap(full, max_width, size) if wrap else [full]
        return {
            "value": full, "lines": lines, "size": size, "x": x, "y": y,
            "anchor": anchor, "rotation": rotation,
            "bounds": self.bounds(x, y, lines, size, anchor, rotation),
        }


def wrap_text(value, max_width, size, font_info=None):
    return TextMeasurer(font_info).wrap(value, max_width, size)


def _union(bounds):
    valid = [item for item in bounds if item]
    if not valid:
        return {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0,
                "width": 0.0, "height": 0.0}
    left = min(item["left"] for item in valid)
    top = min(item["top"] for item in valid)
    right = max(item["right"] for item in valid)
    bottom = max(item["bottom"] for item in valid)
    return {"left": left, "top": top, "right": right, "bottom": bottom,
            "width": right - left, "height": bottom - top}


def _position_bounds(left, top, right, bottom):
    return {"left": left, "top": top, "right": right, "bottom": bottom,
            "width": right - left, "height": bottom - top}


def _scaled(value, low, high, start, end, scale="linear"):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if scale == "log":
        if number <= 0 or low <= 0 or high <= low:
            return None
        position = (math.log10(number) - math.log10(low)) / (math.log10(high) - math.log10(low))
    else:
        position = 0.5 if high == low else (number - low) / (high - low)
    return start + position * (end - start)


def _legend(measurer, series, plot_left, plot_right, cell_y, base_plot_top,
            multi, title_block, font_size):
    if not series:
        return {"columns": 0, "entries": [], "adaptive": False,
                "plot_top": base_plot_top, "bounds": None}
    original_width = max(110.0, min(240.0, (plot_right - plot_left + 10.0) / max(1, len(series))))
    first_y = cell_y + (51 if multi else 26)
    if multi and title_block:
        first_y = max(first_y, title_block["bounds"]["bottom"] + font_size + 9)
    original_rows = int(math.ceil(len(series) / 4.0))
    original_bottom = first_y + (original_rows - 1) * 23 + font_size * 0.30
    widths = [measurer.width(entry.get("name"), font_size) for entry in series]
    original_fits = all(width + 20 <= original_width for width in widths)
    if original_fits and original_bottom < base_plot_top - 7:
        original_right = max(
            plot_left + (index % 4) * original_width + 20 + width
            for index, width in enumerate(widths)
        )
        original_fits = original_right <= plot_right + 30
    entries = []
    if original_fits:
        for index, entry in enumerate(series):
            x = plot_left + (index % 4) * original_width
            y = first_y + (index // 4) * 23
            block = measurer.block(entry.get("name"), original_width - 20, font_size,
                                   x + 20, y, wrap=False)
            bounds = _union([block["bounds"], _position_bounds(x, y - 10, x + 14, y)])
            entries.append({"index": index, "series_id": entry.get("series_id"),
                            "x": x, "y": y, "text": block, "bounds": bounds})
        return {"columns": min(4, len(series)), "entries": entries, "adaptive": False,
                "entry_width": original_width, "plot_top": base_plot_top,
                "bounds": _union([entry["bounds"] for entry in entries])}

    available = max(60.0, plot_right - plot_left)
    desired = max(110.0, min(240.0, max(widths, default=0.0) + 30.0))
    columns = min(4, len(series), max(1, int(available / desired)))
    columns = min(columns, max(1, int(available / 90.0)))
    entry_width = available / columns
    for row_start in range(0, len(series), columns):
        row_entries = []
        for index in range(row_start, min(row_start + columns, len(series))):
            entry = series[index]
            x = plot_left + (index % columns) * entry_width
            block = measurer.block(entry.get("name"), max(24.0, entry_width - 27), font_size, x + 20, 0)
            row_entries.append({"index": index, "series_id": entry.get("series_id"),
                                "x": x, "text": block})
        max_lines = max(len(entry["text"]["lines"]) for entry in row_entries)
        row_y = first_y if not entries else next_y
        next_y = row_y + max(23.0, max_lines * measurer.line_height(font_size) + 7.0)
        for entry in row_entries:
            block = entry["text"]
            block["y"] = row_y
            block["bounds"] = measurer.bounds(block["x"], row_y, block["lines"],
                                               font_size, block["anchor"], 0)
            entry["y"] = row_y
            entry["bounds"] = _union([block["bounds"],
                                      _position_bounds(entry["x"], row_y - 10, entry["x"] + 14, row_y)])
            entries.append(entry)
    bottom = max(entry["bounds"]["bottom"] for entry in entries)
    return {"columns": columns, "entries": entries, "adaptive": True,
            "entry_width": entry_width, "plot_top": max(base_plot_top, bottom + 12),
            "bounds": _union([entry["bounds"] for entry in entries])}


def _numeric_subset(ticks, positions, widths, spacing, angle=0):
    """Deterministically thin numeric ticks, retaining source tick dictionaries."""
    count = len(ticks)
    if count <= 1:
        return list(range(count))
    cosine = abs(math.cos(math.radians(angle)))
    projected = [max(8.0, width * cosine + spacing * 0.15) for width in widths]

    def fits(indices):
        for left, right in zip(indices, indices[1:]):
            needed = (projected[left] + projected[right]) / 2.0 + 7.0
            if abs(positions[right] - positions[left]) < needed:
                return False
        return True

    for stride in range(1, count + 1):
        indices = list(range(0, count, stride))
        if indices[-1] != count - 1:
            indices.append(count - 1)
        if fits(indices):
            return indices
    # Greedy is a stable final fallback when a forced endpoint is exceptionally wide.
    indices = [0]
    for index in range(1, count):
        if fits(indices + [index]):
            indices.append(index)
    return indices


def _x_ticks(measurer, panel_map, plot_left, plot_right, plot_bottom, size,
             auto_fit, canvas_width, y_offset=0):
    all_ticks = list(panel_map.get("x_ticks", []))
    numeric = panel_map.get("x_kind") == "numeric"
    categories = panel_map.get("categories", [])
    positions, valid_ticks = [], []
    for tick in all_ticks:
        if numeric:
            domain = panel_map.get("x_domain") or [0, 1]
            x = _scaled(tick.get("value"), domain[0], domain[1], plot_left, plot_right,
                        panel_map.get("x_scale", "linear"))
        else:
            x = plot_left + (_number(tick.get("value"), 0) + 0.5) * (plot_right - plot_left) / max(1, len(categories))
        if x is not None and math.isfinite(x):
            valid_ticks.append(tick)
            positions.append(x)
    if not valid_ticks:
        return {"entries": [], "omitted_tick_ids": [], "rotation": 0, "bounds": None}
    widths = [measurer.width(tick.get("label"), size) for tick in valid_ticks]
    slot = (plot_right - plot_left) / max(1, len(valid_ticks) if numeric else len(categories))
    horizontal = not any(
        abs(positions[right] - positions[left]) < (widths[right] + widths[left]) / 2.0 + 6.0
        for left, right in zip(range(len(positions)), range(1, len(positions)))
    )
    selected = list(range(len(valid_ticks)))
    rotation = 0
    wrapped = False
    if numeric and not horizontal:
        selected = _numeric_subset(valid_ticks, positions, widths, 6)
        horizontal = all(
            abs(positions[right] - positions[left]) >= (widths[right] + widths[left]) / 2.0 + 6.0
            for left, right in zip(selected, selected[1:])
        )
    if not horizontal:
        # Try measured horizontal wrapping first.  It is preferable for a few long
        # categories and avoids pushing rotated scientific names off the canvas.
        trial_lines = [measurer.wrap(tick.get("label"), max(26.0, min(180.0, slot - 5.0)), size)
                       for tick in valid_ticks]
        max_lines = max(len(lines) for lines in trial_lines)
        if max_lines <= 3 and all(measurer.width(line, size) <= slot + 1 for lines in trial_lines for line in lines):
            wrapped = True
        else:
            rotation = -35
            if numeric:
                selected = _numeric_subset(valid_ticks, positions, widths, 6, rotation)
    # Extremely long isolated numeric labels are split instead of creating an
    # unbounded horizontal canvas.  Their complete original value remains in attrs.
    if horizontal and any(width > max(180.0, (plot_right - plot_left) * 0.55) for width in widths):
        wrapped = True
    entries = []
    for index in selected:
        tick = valid_ticks[index]
        label = tick.get("label")
        x = positions[index]
        angle = rotation
        anchor = "end" if angle else "middle"
        if angle and x < plot_left + (plot_right - plot_left) * 0.08:
            angle, anchor = 35, "start"
        if wrapped and not angle:
            wrap_width = max(24.0, min(180.0, slot - 4.0 if slot > 30 else slot))
            lines = measurer.wrap(label, wrap_width, size)
        elif angle:
            lines = measurer.wrap(label, max(70.0, min(220.0, (plot_right - plot_left) * 0.32)), size)
        else:
            lines = [quote_cell(label)]
        y = plot_bottom + (22 if angle else 24) + y_offset
        block = measurer.block(label, slot, size, x, y, anchor, angle, lines=lines)
        if not auto_fit:
            # At fixed canvas edges, flip rotated labels inward where possible.
            if block["bounds"]["left"] < 3 and angle < 0:
                angle, anchor = 35, "start"
                block = measurer.block(label, slot, size, x, y, anchor, angle, lines=lines)
            elif block["bounds"]["right"] > canvas_width - 3 and angle > 0:
                angle, anchor = -35, "end"
                block = measurer.block(label, slot, size, x, y, anchor, angle, lines=lines)
            if block["bounds"]["width"] > canvas_width - 6 and canvas_width > 6:
                if angle:
                    cosine = max(0.35, abs(math.cos(math.radians(angle))))
                    lines = measurer.wrap(label, max(1.0, (canvas_width - 8) / cosine), size)
                else:
                    lines = measurer.wrap(label, max(1.0, canvas_width - 8), size)
                block = measurer.block(label, slot, size, x, y, anchor, angle, lines=lines)
            # Keep the original tick coordinate in the audit while allowing an edge
            # label's anchor to move inward on a non-expanding canvas.
            shift = 0.0
            if block["bounds"]["left"] < 3:
                shift = 3 - block["bounds"]["left"]
            elif block["bounds"]["right"] > canvas_width - 3:
                shift = canvas_width - 3 - block["bounds"]["right"]
            if shift:
                block["x"] += shift
                block["bounds"] = measurer.bounds(block["x"], block["y"], block["lines"],
                                                   size, anchor, angle)
        entries.append({"tick": tick.get("tick"), "value": tick.get("value"), "tick_x": x,
                        "label": quote_cell(label), "text": block})
    displayed = {entry["tick"] for entry in entries}
    return {"entries": entries,
            "omitted_tick_ids": [tick.get("tick") for tick in valid_ticks if tick.get("tick") not in displayed],
            "rotation": rotation, "wrapped": wrapped,
            "bounds": _union([entry["text"]["bounds"] for entry in entries])}


def _build_panel(measurer, panel, panel_map, p_index, columns, cell_x, cell_y,
                 cell_width, cell_height, canvas, font_style, auto_fit,
                 canvas_width, aligned_top=None, plot_height_override=None):
    multi = columns > 1 or bool(panel.get("_multi_panel"))
    chart_type = panel.get("chart_type")
    series = list(panel.get("series", []))
    categories = list(panel_map.get("categories", []))
    base_panel_width = _number(canvas.get("panel_width"), 760)
    base_panel_height = _number(canvas.get("panel_height"), 520)
    base_plot_height = max(60.0, base_panel_height - 165)
    base_plot_width = max(100.0, base_panel_width - 60)
    tick_size = _number(font_style.get("tick_size"), 13)
    axis_size = _number(font_style.get("axis_size"), 16)
    legend_size = _number(font_style.get("legend_size"), 14)
    value_size = _number(font_style.get("value_size"), 11)
    left_inset = 24.0
    heat_rows = []
    desired_plot_width = base_plot_width
    desired_plot_height = base_plot_height
    # Preserve every y/color tick where possible: measured multi-line tick heights
    # can request more plot height instead of colliding at a crowded domain.
    tick_stack = 0.0
    for tick in panel_map.get("y_ticks", []):
        measured_size = value_size if chart_type == "heatmap" else tick_size
        label = tick.get("label")
        lines = measurer.wrap(label, 180.0, measured_size) if measurer.width(label, measured_size) > 180.0 else [quote_cell(label)]
        tick_stack += max(measured_size + 7.0, len(lines) * measurer.line_height(measured_size) + 4.0)
    desired_plot_height = max(desired_plot_height, tick_stack + 8.0)
    if chart_type == "heatmap":
        wrap_width = max(60.0, min(220.0, cell_width * 0.28))
        for index, entry in enumerate(series):
            block = measurer.block(entry.get("name"), wrap_width, tick_size, 0, 0, "end")
            heat_rows.append(block)
        max_row_width = max((max((measurer.width(line, tick_size) for line in block["lines"]), default=0.0)
                             for block in heat_rows), default=0.0)
        left_inset = max(24.0, max_row_width + 48.0)
        if panel.get("show_values") or any(mark.get("significance") for mark in panel.get("_marks", [])):
            marks = list(panel.get("_marks", []))
            column_widths = []
            for category in categories:
                own = [mark for mark in marks if quote_cell(mark.get("x")) == quote_cell(category)]
                width = max([measurer.width(mark.get("display_value"), value_size) for mark in own
                             if panel.get("show_values")] +
                            [measurer.width(mark.get("significance"), legend_size) for mark in own
                             if mark.get("significance")] or [0.0])
                # Ordinary markers retain their measured width.  Paragraph-length
                # source annotations wrap/shrink inside a bounded cell instead of
                # forcing an extreme whole-figure aspect ratio.
                column_widths.append(min(_MAX_EXTENT, min(240.0, width + 9.0)))
            if column_widths:
                # Bound total automatic growth as well as each individual request.
                # Explicit larger base panels remain legal; long mandatory text that
                # cannot fit is reported by the cell renderer instead of expanding
                # without limit here.
                growth_limit = max(base_plot_width, 2400.0)
                desired_plot_width = max(desired_plot_width, min(growth_limit, sum(column_widths)))
        row_heights = []
        for index, entry in enumerate(series):
            own = [mark for mark in panel.get("_marks", []) if mark.get("series_id") == entry.get("series_id")]
            required = len(heat_rows[index]["lines"]) * measurer.line_height(tick_size) + 8.0
            if panel.get("show_values"):
                required = max(required, value_size + 9.0)
            if any(mark.get("significance") for mark in own):
                required = max(required, value_size * 1.30 + legend_size * 1.30 + 24.0
                               if panel.get("show_values") else legend_size * 1.30 + 9.0)
            row_heights.append(required)
        if row_heights:
            desired_plot_height = max(desired_plot_height, sum(row_heights))
    desired_width = min(_MAX_EXTENT, left_inset + desired_plot_width + 36.0)
    plot_left = cell_x + left_inset
    plot_right = max(plot_left + 60.0, cell_x + cell_width - 36.0)
    if auto_fit:
        plot_right = max(plot_right, plot_left + desired_plot_width)
    plot_top = cell_y + (78 if multi else 50)
    title_block = None
    if multi:
        title_value = panel.get("title") or chr(97 + p_index)
        title_block = measurer.block(title_value, max(36.0, cell_width - 8), axis_size,
                                     cell_x + 4, cell_y + 21, "start")
    base_plot_top = plot_top
    if chart_type == "heatmap":
        legend = {"columns": 0, "entries": [], "adaptive": False,
                  "plot_top": base_plot_top, "bounds": None}
    else:
        legend = _legend(measurer, series, plot_left, plot_right, cell_y,
                         base_plot_top, multi, title_block, legend_size)
    own_plot_top = legend["plot_top"]
    plot_top = own_plot_top if auto_fit else max(own_plot_top, aligned_top if aligned_top is not None else own_plot_top)
    default_bottom_space = 87.0 if multi else 115.0
    plot_height = desired_plot_height if auto_fit else max(50.0, cell_height - (plot_top - cell_y) - default_bottom_space)
    if plot_height_override is not None:
        plot_height = max(50.0, plot_height_override)
    plot_bottom = plot_top + plot_height

    # Reserve measured headroom only when extreme bar/box annotations would reach
    # the title/legend.  This moves the whole plot, never its y-domain or data.
    required_plot_top = own_plot_top
    if auto_fit and chart_type in {"bar", "box"}:
        header_bounds = [legend["bounds"] if legend.get("bounds") else None,
                         title_block["bounds"] if title_block else None]
        header_bottom = max((item["bottom"] for item in header_bounds if item), default=cell_y)
        safe_top = header_bottom + 7.0
        top_delta = 0.0

        def estimate_y(value):
            return _scaled(value, panel_map.get("y_min"), panel_map.get("y_max"),
                           plot_bottom, plot_top, panel_map.get("y_scale", "linear"))

        for mark in panel.get("_marks", []):
            if chart_type == "bar":
                value = _number(mark.get("y"), float("nan"))
                if not math.isfinite(value) or value < 0:
                    continue
                extreme_value = value + max(0.0, _number(mark.get("err"), 0))
                extreme = estimate_y(extreme_value)
                point_y = estimate_y(value)
                if extreme is None or point_y is None:
                    continue
                extreme = min(extreme, point_y)
                if panel.get("show_values") and mark.get("significance"):
                    label_top = extreme - 15.0 - value_size - legend_size
                elif panel.get("show_values"):
                    label_top = extreme - 8.0 - value_size
                elif mark.get("significance"):
                    label_top = extreme - 11.0 - legend_size
                else:
                    continue
                top_delta = max(top_delta, safe_top - label_top)
            elif mark.get("significance") and isinstance(mark.get("box"), dict):
                box = mark["box"]
                values = [box.get("whisker_high")] + [item.get("value") for item in box.get("outliers", [])]
                positions = [estimate_y(value) for value in values]
                positions = [value for value in positions if value is not None]
                if positions:
                    label_top = min(positions) - 9.0 - legend_size
                    top_delta = max(top_delta, safe_top - label_top)
        required_plot_top = own_plot_top + top_delta
        plot_top = max(required_plot_top, aligned_top if aligned_top is not None else required_plot_top)
        plot_bottom = plot_top + plot_height
    if auto_fit:
        plot_top = max(required_plot_top, aligned_top if aligned_top is not None else required_plot_top)
        plot_bottom = plot_top + plot_height

    # Negative bar value/significance stacks remain outside the mark and below its
    # error extreme.  Move ticks/axis/notes downward rather than collide with them.
    x_tick_offset = 0.0
    if chart_type == "bar":
        for mark in panel.get("_marks", []):
            value = _number(mark.get("y"), float("nan"))
            if not math.isfinite(value) or value >= 0:
                continue
            point_y = _scaled(value, panel_map.get("y_min"), panel_map.get("y_max"),
                              plot_bottom, plot_top, panel_map.get("y_scale", "linear"))
            error_y = _scaled(value - max(0.0, _number(mark.get("err"), 0)),
                              panel_map.get("y_min"), panel_map.get("y_max"),
                              plot_bottom, plot_top, panel_map.get("y_scale", "linear"))
            if point_y is None:
                continue
            extreme = max(point_y, error_y if error_y is not None else point_y)
            annotation_bottom = extreme + 4.0
            if panel.get("show_values"):
                annotation_bottom = extreme + 17.0 + value_size * 0.30
            if mark.get("significance"):
                annotation_bottom += legend_size * 1.30 + 5.0
            tick_top = plot_bottom + 24.0 - tick_size
            x_tick_offset = max(x_tick_offset, annotation_bottom + 8.0 - tick_top)

    x_ticks = _x_ticks(measurer, panel_map, plot_left, plot_right, plot_bottom,
                       tick_size, auto_fit, canvas_width, x_tick_offset)
    tick_bottom = x_ticks["bounds"]["bottom"] if x_ticks["bounds"] else plot_bottom + 24 + tick_size * 0.3
    x_axis_y = max(plot_bottom + (83 if x_ticks["rotation"] else 55), tick_bottom + 28)
    x_axis_value = _axis_label(panel.get("x_label"), panel.get("x_unit"))
    x_axis = measurer.block(x_axis_value, max(40.0, plot_right - plot_left), axis_size,
                            (plot_left + plot_right) / 2, x_axis_y, "middle")

    y_tick_blocks = []
    if chart_type != "heatmap":
        for tick in panel_map.get("y_ticks", []):
            y = _scaled(tick.get("value"), panel_map.get("y_min"), panel_map.get("y_max"),
                        plot_bottom, plot_top, panel_map.get("y_scale", "linear"))
            if y is None:
                continue
            label = tick.get("label")
            width = measurer.width(label, tick_size)
            lines = measurer.wrap(label, 180.0, tick_size) if width > 180.0 else [quote_cell(label)]
            line_height = measurer.line_height(tick_size)
            first_y = y + 4 - (len(lines) - 1) * line_height / 2.0
            block = measurer.block(label, 180.0, tick_size, plot_left - 11, first_y, "end", lines=lines)
            y_tick_blocks.append({"tick": tick.get("tick"), "value": tick.get("value"), "y": y, "text": block})
    y_tick_left = min([block["text"]["bounds"]["left"] for block in y_tick_blocks] or [plot_left - 35])
    y_axis_value = _axis_label(panel.get("y_label"), panel.get("y_unit"))
    y_axis_x = cell_x - 27
    y_axis_y = (plot_top + plot_bottom) / 2
    y_axis = measurer.block(y_axis_value, max(100.0, plot_height - 16), axis_size,
                            y_axis_x, y_axis_y, "middle", -90)
    if chart_type != "heatmap":
        overlap = y_axis["bounds"]["right"] + 10 - y_tick_left
        if overlap > 0:
            y_axis_x -= overlap
            y_axis = measurer.block(y_axis_value, max(100.0, plot_height - 16), axis_size,
                                    y_axis_x, y_axis_y, "middle", -90)

    heat_colorbar = None
    if chart_type == "heatmap":
        cell_height = plot_height / max(1, len(series))
        for index, block in enumerate(heat_rows):
            row_y = plot_top + (index + 0.5) * cell_height + 4
            block["x"] = plot_left - 10
            block["y"] = row_y - (len(block["lines"]) - 1) * measurer.line_height(tick_size) / 2.0
            block["anchor"] = "end"
            block["bounds"] = measurer.bounds(block["x"], block["y"], block["lines"],
                                               tick_size, "end", 0)
        bar_x = plot_right + 18
        bar_width = 12.0
        tick_blocks = []
        tick_right = bar_x + bar_width
        for tick in panel_map.get("y_ticks", []):
            value = tick.get("value")
            if value is None or not (panel_map.get("y_min") <= value <= panel_map.get("y_max")):
                continue
            y = _scaled(value, panel_map.get("y_min"), panel_map.get("y_max"),
                        plot_bottom, plot_top, panel_map.get("y_scale", "linear"))
            if y is None:
                continue
            label = tick.get("label")
            lines = measurer.wrap(label, 180.0, value_size) if measurer.width(label, value_size) > 180.0 else [quote_cell(label)]
            first_y = y + 4 - (len(lines) - 1) * measurer.line_height(value_size) / 2.0
            block = measurer.block(label, 180.0, value_size,
                                   bar_x + bar_width + 5, first_y, "start", lines=lines)
            tick_blocks.append({"tick": tick.get("tick"), "text": block})
            tick_right = max(tick_right, block["bounds"]["right"])
        color_value = _axis_label(panel.get("color_label") or panel.get("y_label"), panel.get("color_unit"))
        color_x = tick_right + 13 + value_size / 2.0
        color_y = (plot_top + plot_bottom) / 2
        color_title = measurer.block(color_value, max(100.0, plot_height - 12), value_size,
                                     color_x, color_y, "middle", -90)
        heat_colorbar = {"bar_x": bar_x, "bar_width": bar_width,
                         "ticks": tick_blocks, "title": color_title,
                         "bounds": _union([color_title["bounds"]] + [item["text"]["bounds"] for item in tick_blocks] +
                                          [_position_bounds(bar_x, plot_top, bar_x + bar_width, plot_bottom)])}

    notes = []
    note_y = x_axis["y"] + (len(x_axis["lines"]) - 1) * measurer.line_height(axis_size) + 24
    for note in panel_map.get("annotation_notes", []):
        block = measurer.block(note, max(40.0, plot_right - plot_left), 11,
                               plot_left, note_y, "start")
        notes.append(block)
        note_y = block["y"] + len(block["lines"]) * measurer.line_height(11) + 4

    content_parts = [_position_bounds(plot_left, plot_top, plot_right, plot_bottom),
                     x_axis["bounds"], y_axis["bounds"], x_ticks["bounds"]]
    content_parts.extend(item["text"]["bounds"] for item in y_tick_blocks)
    content_parts.extend(block["bounds"] for block in notes)
    if title_block:
        content_parts.append(title_block["bounds"])
    if legend.get("bounds"):
        content_parts.append(legend["bounds"])
    if chart_type == "heatmap":
        content_parts.extend(block["bounds"] for block in heat_rows)
        content_parts.append(heat_colorbar["bounds"])
    content_bounds = _union(content_parts)
    desired_height = max(base_panel_height, content_bounds["bottom"] - cell_y + 18.0)
    return {
        "panel": panel.get("panel_id"), "index": p_index,
        "row": p_index // columns, "column": p_index % columns,
        "cell": {"x": cell_x, "y": cell_y, "width": cell_width, "height": cell_height},
        "plot_left": plot_left, "plot_top": plot_top, "plot_right": plot_right,
        "plot_bottom": plot_bottom, "plot_width": plot_right - plot_left,
        "plot_height": plot_height, "left_inset": left_inset,
        "required_plot_top": required_plot_top,
        "bounds": [plot_left, plot_top, plot_right, plot_bottom],
        "content_bounds": content_bounds, "desired_width": desired_width,
        "desired_height": desired_height, "desired_plot_height": desired_plot_height,
        "title": title_block, "legend": legend, "x_ticks": x_ticks,
        "y_ticks": y_tick_blocks, "x_axis": x_axis, "y_axis": y_axis,
        "notes": notes, "heat_rows": heat_rows, "heat_colorbar": heat_colorbar,
    }


def measure_figure(spec, data_map, style, font_info):
    """Two-pass measured figure layout; returned data is JSON serializable."""
    canvas = style.get("canvas", {})
    font_style = style.get("fonts", {})
    panel_maps = {panel.get("panel_id"): panel for panel in data_map.get("panels", [])}
    panels = [panel for panel in spec.get("panels", []) if panel.get("panel_id") in panel_maps]
    columns = 1 if len(panels) == 1 else 2
    rows = int(math.ceil(len(panels) / float(columns)))
    auto_fit = canvas.get("auto_fit", True) is not False
    panel_width = max(1.0, _number(canvas.get("panel_width"), 760))
    panel_height = max(1.0, _number(canvas.get("panel_height"), 520))
    requested_gap_x = max(0.0, _number(canvas.get("gap_x"), 100))
    gap_y = max(0.0, _number(canvas.get("gap_y"), 100))
    requested_left = max(0.0, _number(canvas.get("margin_left"), 120))
    requested_top = max(0.0, _number(canvas.get("margin_top"), 80))
    outer_right = max(0.0, _number(canvas.get("margin_right"), 45))
    outer_bottom = max(0.0, _number(canvas.get("margin_bottom"), 120))
    caption_space = 90.0 if spec.get("caption") else 35.0
    requested_width = int(round(requested_left + columns * panel_width + (columns - 1) * requested_gap_x + outer_right))
    requested_height = int(round(requested_top + rows * panel_height + (rows - 1) * gap_y + outer_bottom + caption_space))
    measurer = TextMeasurer(font_info)
    warnings = []

    def warn(code, message, panel=None, **detail):
        item = {"code": code, "message": message}
        if panel is not None:
            item["panel"] = panel
        item.update(detail)
        if item not in warnings:
            warnings.append(item)

    # Attach only transient render context to copies; caller specs/data remain intact.
    work_panels = []
    for panel in panels:
        copied = dict(panel)
        copied["_multi_panel"] = len(panels) > 1
        copied["_marks"] = [mark for mark in data_map.get("marks", []) if mark.get("panel") == panel.get("panel_id")]
        work_panels.append(copied)

    title_size = _number(font_style.get("title_size"), 22)
    title_value = spec.get("title") or ""
    title_max_width = max(100.0, requested_width - requested_left - outer_right)
    root_title = measurer.block(title_value, title_max_width, title_size,
                                requested_width / 2.0, 34, "middle") if title_value else None
    outer_top = requested_top
    if auto_fit and root_title:
        outer_top = max(outer_top, root_title["bounds"]["bottom"] + 30)

    column_widths = [panel_width for _ in range(columns)]
    row_heights = [panel_height for _ in range(rows)]
    aligned_tops = [None for _ in range(rows)]
    reductions = {}
    gap_x = requested_gap_x
    outer_left = requested_left

    def build_all():
        cell_xs = []
        cursor = outer_left
        for width in column_widths:
            cell_xs.append(cursor)
            cursor += width + gap_x
        cell_ys = []
        cursor = outer_top
        for height in row_heights:
            cell_ys.append(cursor)
            cursor += height + gap_y
        built = []
        for index, panel in enumerate(work_panels):
            row, column = divmod(index, columns)
            built.append(_build_panel(
                measurer, panel, panel_maps[panel.get("panel_id")], index, columns,
                cell_xs[column], cell_ys[row], column_widths[column], row_heights[row],
                canvas, font_style, auto_fit, requested_width,
                aligned_tops[row], reductions.get(panel.get("panel_id"))))
        return built

    built = build_all()
    for iteration in range(7):
        changed = False
        if auto_fit and iteration < 3:
            new_widths = list(column_widths)
            for layout in built:
                column = layout["column"]
                new_widths[column] = min(_MAX_EXTENT, max(new_widths[column], layout["desired_width"]))
            if any(abs(a - b) > 0.1 for a, b in zip(new_widths, column_widths)):
                column_widths = new_widths
                changed = True
        new_tops = list(aligned_tops)
        for row in range(rows):
            own = [layout for layout in built if layout["row"] == row]
            top = max((layout["required_plot_top"] - layout["cell"]["y"] for layout in own), default=50 if rows == 1 else 78)
            value = own[0]["cell"]["y"] + top if own else None
            if value is not None and (new_tops[row] is None or abs(new_tops[row] - value) > 0.1):
                new_tops[row] = value
                changed = True
        aligned_tops = new_tops
        if auto_fit:
            new_heights = list(row_heights)
            for layout in built:
                row = layout["row"]
                new_heights[row] = min(_MAX_EXTENT, max(new_heights[row], layout["desired_height"]))
            if any(abs(a - b) > 0.1 for a, b in zip(new_heights, row_heights)):
                row_heights = new_heights
                changed = True
        else:
            for layout in built:
                limit = layout["cell"]["y"] + layout["cell"]["height"] - 12
                excess = layout["content_bounds"]["bottom"] - limit
                panel_id = layout["panel"]
                if excess > 1 and layout["plot_height"] > 51:
                    old = reductions.get(panel_id, layout["plot_height"])
                    reductions[panel_id] = max(50.0, old - excess - 1)
                    changed = True
                    warn("fixed_canvas_plot_reduced", "Plot height was reduced to retain wrapped labels inside the declared canvas.", panel_id, severity="advisory")
        if not changed:
            break
        built = build_all()

    if auto_fit:
        # Resolve measured content that reaches into an inter-panel gap.  Two passes
        # suffice because only cells to the right move when the common gap grows.
        for _ in range(2):
            extra = 0.0
            for row in range(rows):
                own = sorted((layout for layout in built if layout["row"] == row), key=lambda item: item["column"])
                for left, right in zip(own, own[1:]):
                    extra = max(extra, left["content_bounds"]["right"] + 24 - right["content_bounds"]["left"])
            if extra <= 0.1:
                break
            gap_x += extra
            built = build_all()
        min_left = min([layout["content_bounds"]["left"] for layout in built] +
                       ([root_title["bounds"]["left"]] if root_title else [0.0]))
        if min_left < 12:
            outer_left += 12 - min_left
            built = build_all()

    effective_width = requested_width
    if auto_fit:
        effective_width = max(requested_width, int(math.ceil(
            outer_left + sum(column_widths) + (columns - 1) * gap_x + outer_right)))
        max_right = max([layout["content_bounds"]["right"] for layout in built] +
                        ([root_title["bounds"]["right"]] if root_title else [0.0]))
        effective_width = max(effective_width, int(math.ceil(max_right + 24)))
        # Re-measure root title for the final width; it remains centered and wrapped.
        if root_title:
            root_title = measurer.block(title_value, max(100.0, effective_width - outer_left - outer_right),
                                        title_size, effective_width / 2.0, 34, "middle")

    caption_value = spec.get("caption") or "Editable source: figure.svg. Every plotted value is indexed in data_map.json; annotation decisions: annotation_check.json."
    caption_size = 12.0
    caption_lines = measurer.wrap(caption_value, max(100.0, effective_width - outer_left - outer_right), caption_size)
    caption_lh = measurer.line_height(caption_size)
    base_height = outer_top + sum(row_heights) + (rows - 1) * gap_y + outer_bottom + caption_space
    effective_height = requested_height if not auto_fit else max(requested_height, int(math.ceil(base_height)))
    caption_y = effective_height - 30 - (len(caption_lines) - 1) * caption_lh
    caption = measurer.block(caption_value, max(100.0, effective_width - outer_left - outer_right),
                             caption_size, outer_left, caption_y, "start", lines=caption_lines)
    last_panel_content = max((layout["content_bounds"]["bottom"] for layout in built), default=outer_top)
    if auto_fit and caption["bounds"]["top"] < last_panel_content + 24:
        effective_height += int(math.ceil(last_panel_content + 24 - caption["bounds"]["top"]))
        caption_y = effective_height - 30 - (len(caption_lines) - 1) * caption_lh
        caption = measurer.block(caption_value, max(100.0, effective_width - outer_left - outer_right),
                                 caption_size, outer_left, caption_y, "start", lines=caption_lines)

    if not auto_fit:
        if root_title and (root_title["bounds"]["left"] < 1 or root_title["bounds"]["right"] > effective_width - 1
                           or root_title["bounds"]["bottom"] > outer_top - 6):
            warn("fixed_canvas_root_title_overflow", "The wrapped root title exceeds its declared header space.", bounds=root_title["bounds"])
        if caption["bounds"]["left"] < 1 or caption["bounds"]["right"] > effective_width - 1 or caption["bounds"]["top"] < 1:
            warn("fixed_canvas_caption_overflow", "The full caption could not be contained by the declared canvas.", bounds=caption["bounds"])

    for layout in built:
        bounds = layout["content_bounds"]
        if not auto_fit:
            if bounds["left"] < 1 or bounds["right"] > effective_width - 1:
                warn("fixed_canvas_horizontal_overflow", "Mandatory text exceeds the declared width; wrapping/plot reduction could not fully resolve it.",
                     layout["panel"], bounds=bounds)
            if bounds["bottom"] > caption["bounds"]["top"] - 8:
                warn("fixed_canvas_vertical_collision", "Panel content approaches or crosses the caption in the declared height.",
                     layout["panel"], bounds=bounds)
            if layout["plot_width"] < 180:
                warn("fixed_canvas_narrow_plot", "Plot width was reduced below 180 px to preserve mandatory labels.", layout["panel"])
        layout["bounds"] = [layout["plot_left"], layout["plot_top"], layout["plot_right"], layout["plot_bottom"]]
        layout.pop("desired_width", None)
        layout.pop("desired_height", None)
        layout.pop("desired_plot_height", None)

    legend_layouts = []
    for layout in built:
        legend = layout["legend"]
        legend_layouts.append({
            "panel": layout["panel"], "measurement": measurer.method,
            "columns": legend["columns"], "adaptive": legend["adaptive"],
            "entries": [{"series_id": entry["series_id"], "index": entry["index"],
                         "bounds": entry["bounds"], "lines": entry["text"]["lines"]}
                        for entry in legend["entries"]],
            "status": "pass",
        })

    return {
        "auto_fit": auto_fit, "width": int(effective_width), "height": int(effective_height),
        "requested_width": requested_width, "requested_height": requested_height,
        "requested_canvas": {"width_px": requested_width, "height_px": requested_height,
                             "panel_width": panel_width, "panel_height": panel_height,
                             "gap_x": requested_gap_x, "gap_y": gap_y,
                             "margin_left": requested_left, "margin_right": outer_right,
                             "margin_top": requested_top, "margin_bottom": outer_bottom,
                             "auto_fit": canvas.get("auto_fit", None)},
        "effective_canvas": {"width_px": int(effective_width), "height_px": int(effective_height),
                             "auto_fit": auto_fit, "column_widths": column_widths,
                             "row_heights": row_heights, "gap_x": gap_x, "gap_y": gap_y,
                             "margin_left": outer_left, "margin_right": outer_right,
                             "margin_top": outer_top, "margin_bottom": outer_bottom},
        "text_measurement": measurer.method,
        "root_title": root_title, "caption": caption, "panels": built,
        "panel_maps": panel_maps, "legend_layouts": legend_layouts,
        "layout_warnings": warnings,
        "layout_status": "pass" if not warnings else "warning",
    }
