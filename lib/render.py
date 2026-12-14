import html
import math
import re
import unicodedata

from .util import as_float, quote_cell


def esc(value):
    return html.escape(quote_cell(value), quote=True)


def text(x, y, value, size=14, anchor="start", extra=""):
    return '<text x="%.2f" y="%.2f" font-size="%s" text-anchor="%s" %s>%s</text>' % (x, y, size, anchor, extra, esc(value))


def _scaled(value, low, high, start, end, scale="linear"):
    number = as_float(value)
    if number is None:
        return None
    if scale == "log":
        if number <= 0 or low <= 0 or high <= low:
            return None
        position = (math.log10(number) - math.log10(low)) / (math.log10(high) - math.log10(low))
    else:
        if high == low:
            position = 0.5
        else:
            position = (number - low) / (high - low)
    return start + position * (end - start)


def _axis_label(label, unit):
    label = quote_cell(label)
    if unit and quote_cell(unit) not in label:
        return "%s (%s)" % (label, unit)
    return label


def _hex_rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[index:index + 2], 16) for index in (0, 2, 4))


def _color_mix(colors, fraction):
    if len(colors) == 1 or fraction <= 0:
        return colors[0]
    if fraction >= 1:
        return colors[-1]
    position = fraction * (len(colors) - 1)
    left = int(math.floor(position))
    right = min(left + 1, len(colors) - 1)
    weight = position - left
    rgb_left, rgb_right = _hex_rgb(colors[left]), _hex_rgb(colors[right])
    rgb = tuple(round(rgb_left[index] * (1 - weight) + rgb_right[index] * weight) for index in range(3))
    return "#%02X%02X%02X" % rgb


def _long_categories(marks):
    return any(len(quote_cell(mark.get("display_x"))) > 10 for mark in marks)


_FONT_ADVANCE_CACHE = {}


def _font_advances(font_info):
    """Read real horizontal advances when the optional fontTools backend is available."""
    key = font_info.get("file")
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
            advances = {codepoint: font["hmtx"].metrics[glyph][0] / units for codepoint, glyph in font.getBestCmap().items()}
            font.close()
        except Exception:
            advances = None
    _FONT_ADVANCE_CACHE[key] = advances
    return advances


def _text_width(value, size, font_info):
    advances = _font_advances(font_info)
    result = 0.0
    for character in str(value):
        if advances is not None:
            result += advances.get(ord(character), 1.0) * size
        else:
            # Conservative layout fallback, never a source for scientific values.
            result += size * (1.0 if unicodedata.east_asian_width(character) in {"W", "F"} else 0.72)
    return result + (0.8 if advances is not None else 2.0)


def _wrap_label(value, max_width, size, font_info):
    tokens = re.findall(r"\S+\s*|\s+", str(value)) or [""]
    lines, current = [], ""
    for token in tokens:
        candidate = current + token
        if current and _text_width(candidate.rstrip(), size, font_info) > max_width:
            lines.append(current.rstrip())
            current = token.lstrip()
        else:
            current = candidate
        while current and _text_width(current.rstrip(), size, font_info) > max_width:
            end = len(current)
            while end > 1 and _text_width(current[:end].rstrip(), size, font_info) > max_width:
                end -= 1
            lines.append(current[:end].rstrip())
            current = current[end:].lstrip()
    if current or not lines:
        lines.append(current.rstrip())
    return lines


def _legend_layout(series, plot_left, cell_x, cell_y, panel_width, original_plot_top, multi_panel, font_size, font_info):
    """Preserve non-overlapping legacy layouts; otherwise fit full labels in bounded rows."""
    available_width = panel_width - 60
    original_width = max(110, min(240, (panel_width - 50) / max(1, len(series))))
    first_y = cell_y + (51 if multi_panel else 26)
    original_rows = int(math.ceil(len(series) / 4.0))
    last_y = first_y + (original_rows - 1) * 23
    widths = [_text_width(entry.get("name"), font_size, font_info) for entry in series]
    if max(widths, default=0) + 26 <= original_width and last_y + font_size * 0.3 < original_plot_top - 8:
        return None
    columns = min(4, len(series), max(1, int(available_width / (max(widths, default=0) + 30))))
    entry_width = available_width / columns
    entries = []
    for row_start in range(0, len(series), columns):
        row_entries = []
        for index in range(row_start, min(row_start + columns, len(series))):
            lines = _wrap_label(series[index].get("name"), entry_width - 30, font_size, font_info)
            row_entries.append({"index": index, "lines": lines})
        max_lines = max(len(entry["lines"]) for entry in row_entries)
        row_y = first_y if not entries else entries[-1]["next_y"]
        for entry in row_entries:
            item_x = plot_left + (entry["index"] % columns) * entry_width
            line_width = max(_text_width(line, font_size, font_info) for line in entry["lines"])
            entry.update({
                "x": item_x, "y": row_y,
                "left": item_x, "right": item_x + 20 + line_width,
                "top": row_y - font_size,
                "bottom": row_y + (len(entry["lines"]) - 1) * (font_size + 2) + font_size * 0.3
            })
        next_y = row_y + max(23, max_lines * (font_size + 2) + 7)
        row_entries[-1]["next_y"] = next_y
        entries.extend(row_entries)
    for entry in entries:
        entry.pop("next_y", None)
    plot_top = max(original_plot_top, max(entry["bottom"] for entry in entries) + 12)
    issues = []
    safe_right = cell_x + panel_width - 12
    for entry in entries:
        if entry["right"] > safe_right or entry["bottom"] >= plot_top - 6:
            issues.append({"series_id": series[entry["index"]].get("series_id"), "bounds": entry})
    return {"columns": columns, "entries": entries, "plot_top": plot_top, "issues": issues,
            "measurement": "fontTools_hmtx" if _font_advances(font_info) is not None else "conservative_unicode_estimate"}


def render_figure(spec, data_map, style, font_info):
    canvas = style["canvas"]
    font_style = style["fonts"]
    colors = style["colors"]
    panel_maps = {panel["panel_id"]: panel for panel in data_map.get("panels", [])}
    panels = [panel for panel in spec.get("panels", []) if panel.get("panel_id") in panel_maps]
    if not panels:
        raise ValueError("No renderable panels in data_map")
    columns = 1 if len(panels) == 1 else 2
    rows = int(math.ceil(len(panels) / float(columns)))
    panel_width = int(canvas.get("panel_width", 760))
    panel_height = int(canvas.get("panel_height", 520))
    has_heatmap = any(panel.get("chart_type") == "heatmap" for panel in panels)
    gap_x = max(int(canvas.get("gap_x", 100)), 180) if has_heatmap else int(canvas.get("gap_x", 100))
    gap_y = int(canvas.get("gap_y", 100))
    outer_left = int(canvas.get("margin_left", 120))
    outer_top = int(canvas.get("margin_top", 80))
    outer_right = max(int(canvas.get("margin_right", 45)), 180) if has_heatmap else int(canvas.get("margin_right", 45))
    outer_bottom = int(canvas.get("margin_bottom", 120))
    caption_space = 90 if spec.get("caption") else 35
    width = outer_left + columns * panel_width + (columns - 1) * gap_x + outer_right
    height = outer_top + rows * panel_height + (rows - 1) * gap_y + outer_bottom + caption_space
    family = esc(font_info["font_family_svg"])
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" aria-labelledby="figure-title figure-desc">' % (width, height, width, height),
        '<title id="figure-title">%s</title>' % esc(spec.get("title") or "Source-bound scientific chart"),
        '<desc id="figure-desc">Editable scientific chart. Numeric values and source locators are in data_map.json.</desc>',
        '<metadata>source_map=data_map.json; numeric_rendering=precalculated; text_editable=true</metadata>',
        '<g id="layer-background"><rect x="0" y="0" width="100%%" height="100%%" fill="%s"/></g>' % esc(style.get("export", {}).get("background", "#FFFFFF")),
        '<g id="layer-root-title" font-family="%s" fill="#17202A">' % family
    ]
    if spec.get("title"):
        out.append(text(width / 2, 34, spec["title"], font_style.get("title_size", 22), "middle", 'font-weight="600"'))
    out.append("</g>")
    rendered_ids, tick_ids = [], []
    panel_layouts, legend_layout_audits = {}, []

    for p_index, panel in enumerate(panels):
        panel_map = panel_maps[panel["panel_id"]]
        row_index, column_index = divmod(p_index, columns)
        cell_x = outer_left + column_index * (panel_width + gap_x)
        cell_y = outer_top + row_index * (panel_height + gap_y)
        plot_left = cell_x + 24
        plot_top = cell_y + (78 if len(panels) > 1 else 50)
        plot_width = panel_width - 60
        plot_height = panel_height - 165
        plot_bottom = plot_top + plot_height
        plot_right = plot_left + plot_width
        panel_layouts[panel["panel_id"]] = [plot_left, plot_top, plot_right, plot_bottom]
        panel_marks = [mark for mark in data_map["marks"] if mark["panel"] == panel["panel_id"]]
        panel_aux = [mark for mark in data_map["auxiliary_marks"] if mark.get("panel") == panel["panel_id"]]
        mark_lookup = {mark["mark"]: mark for mark in panel_marks}
        series = panel.get("series", [])
        series_ids = [entry.get("series_id") for entry in series]
        series_names = {entry.get("series_id"): entry.get("name") for entry in series}
        series_colors = {entry.get("series_id"): colors[index % len(colors)] for index, entry in enumerate(series)}
        legend_layout = None
        if panel["chart_type"] != "heatmap":
            legend_layout = _legend_layout(series, plot_left, cell_x, cell_y, panel_width, plot_top, len(panels) > 1, font_style.get("legend_size", 14), font_info)
        if legend_layout is not None:
            if legend_layout["plot_top"] - cell_y > panel_height - 240:
                raise ValueError("Legend requires more vertical space than this panel permits; increase canvas.panel_height rather than clip scientific labels")
            plot_top = legend_layout["plot_top"]
            plot_bottom = plot_top + plot_height
            panel_layouts[panel["panel_id"]] = [plot_left, plot_top, plot_right, plot_bottom]
            legend_layout_audits.append({"panel": panel["panel_id"], "measurement": legend_layout["measurement"], "columns": legend_layout["columns"], "entries": legend_layout["entries"], "issues": legend_layout["issues"], "status": "pass" if not legend_layout["issues"] else "fail"})
        categories = panel_map.get("categories", [])
        category_index = {quote_cell(value): index for index, value in enumerate(categories)}
        chart_type = panel["chart_type"]

        def y_pos(value):
            return _scaled(value, panel_map["y_min"], panel_map["y_max"], plot_bottom, plot_top, panel_map.get("y_scale", "linear"))

        def x_pos(value, series_id=None):
            if panel_map.get("x_kind") == "numeric":
                number = as_float(value)
                domain = panel_map["x_domain"]
                return _scaled(number, domain[0], domain[1], plot_left, plot_right, panel_map.get("x_scale", "linear"))
            index = category_index.get(quote_cell(value), 0)
            if chart_type in {"bar", "box"}:
                slot = plot_width / max(1, len(categories))
                inner = slot * 0.72
                s_index = series_ids.index(series_id) if series_id in series_ids else 0
                return plot_left + index * slot + (slot - inner) / 2 + (s_index + 0.5) * inner / max(1, len(series_ids))
            if chart_type == "heatmap":
                return plot_left + (index + 0.5) * plot_width / max(1, len(categories))
            return plot_left + (index + 0.5) * plot_width / max(1, len(categories))

        out.append('<g id="%s" font-family="%s" fill="#17202A">' % (esc(panel["panel_id"]), family))
        out.append('<g id="%s-title">' % esc(panel["panel_id"]))
        if panel.get("title") and len(panels) > 1:
            out.append(text(cell_x + 4, cell_y + 21, panel["title"], font_style.get("axis_size", 16), "start", 'font-weight="600"'))
        elif len(panels) > 1:
            out.append(text(cell_x + 4, cell_y + 21, chr(97 + p_index), font_style.get("axis_size", 16), "start", 'font-weight="700"'))
        out.append('</g><g id="%s-grid" stroke="#DDE3EA" stroke-width="%s">' % (esc(panel["panel_id"]), style["lines"].get("grid_width", 0.6)))
        for tick in panel_map["y_ticks"]:
            if chart_type == "heatmap":
                continue
            y = y_pos(tick["value"])
            if y is None:
                continue
            out.append('<g id="%s">' % esc(tick["tick"]))
            out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (plot_left, y, plot_right, y))
            out.append('</g>')
            tick_ids.append(tick["tick"])
        out.append('</g><g id="%s-axes" stroke="#263238" stroke-width="%s" fill="none">' % (esc(panel["panel_id"]), style["lines"].get("axis_width", 1.2)))
        out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (plot_left, plot_top, plot_left, plot_bottom))
        out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (plot_left, plot_bottom, plot_right, plot_bottom))
        out.append('</g><g id="%s-tick-labels">' % esc(panel["panel_id"]))
        for tick in panel_map["y_ticks"]:
            if chart_type == "heatmap":
                continue
            y = y_pos(tick["value"])
            if y is not None:
                out.append(text(plot_left - 11, y + 4, tick["label"], font_style.get("tick_size", 13), "end"))
        rotate = chart_type in {"bar", "box", "heatmap"} and (len(categories) > 5 or _long_categories(panel_marks))
        for tick in panel_map["x_ticks"]:
            if panel_map.get("x_kind") == "numeric":
                x = _scaled(tick["value"], panel_map["x_domain"][0], panel_map["x_domain"][1], plot_left, plot_right, panel_map.get("x_scale", "linear"))
            else:
                x = plot_left + (tick["value"] + 0.5) * plot_width / max(1, len(categories))
            if x is None:
                continue
            if rotate:
                out.append(text(x, plot_bottom + 22, tick["label"], font_style.get("tick_size", 13), "end", 'transform="rotate(-35 %.2f %.2f)"' % (x, plot_bottom + 22)))
            else:
                out.append(text(x, plot_bottom + 24, tick["label"], font_style.get("tick_size", 13), "middle"))
            tick_ids.append(tick["tick"]) if tick["tick"] not in tick_ids else None
        out.append('</g><g id="%s-axis-labels">' % esc(panel["panel_id"]))
        out.append(text((plot_left + plot_right) / 2, plot_bottom + (83 if rotate else 55), _axis_label(panel.get("x_label"), panel.get("x_unit")), font_style.get("axis_size", 16), "middle"))
        y_axis_x = cell_x - 27
        y_axis_y = (plot_top + plot_bottom) / 2
        out.append(text(y_axis_x, y_axis_y, _axis_label(panel.get("y_label"), panel.get("y_unit")), font_style.get("axis_size", 16), "middle", 'transform="rotate(-90 %.2f %.2f)"' % (y_axis_x, y_axis_y)))
        out.append('</g>')

        out.append('<g id="%s-connectors" fill="none" stroke-linecap="round">' % esc(panel["panel_id"]))
        if chart_type == "line":
            for segment in [entry for entry in panel_aux if entry["mark_type"] == "line_segment"]:
                left_mark = mark_lookup[segment["parents"][0]]
                right_mark = mark_lookup[segment["parents"][1]]
                x1, x2 = x_pos(left_mark["x"], left_mark["series_id"]), x_pos(right_mark["x"], right_mark["series_id"])
                y1, y2 = y_pos(left_mark["y"]), y_pos(right_mark["y"])
                if None not in (x1, x2, y1, y2):
                    out.append('<line id="%s" data-source-key="%s" x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="%s"/>' % (esc(segment["mark"]), esc(segment.get("source_key")), x1, y1, x2, y2, series_colors.get(segment["series_id"], colors[0]), style["lines"].get("mark_width", 2.0)))
                    rendered_ids.append(segment["mark"])
        out.append('</g><g id="%s-marks">' % esc(panel["panel_id"]))

        for s_index, entry in enumerate(series):
            series_id = entry.get("series_id")
            own_marks = [mark for mark in panel_marks if mark.get("series_id") == series_id]
            color = series_colors.get(series_id, colors[s_index % len(colors)])
            if chart_type == "bar":
                slot = plot_width / max(1, len(categories))
                bar_width = slot * 0.72 / max(1, len(series)) * 0.88
            elif chart_type == "box" and len(series) > 1:
                slot = plot_width / max(1, len(categories))
                bar_width = min(55.0, slot * 0.72 / len(series) * 0.88)
            else:
                bar_width = min(55.0, plot_width / max(1, len(categories)) * 0.45)
            for mark in own_marks:
                x = x_pos(mark["x"], series_id)
                y = y_pos(mark["y"])
                if x is None or y is None:
                    continue
                out.append('<g id="%s" data-source-key="%s" data-value="%s">' % (esc(mark["mark"]), esc(mark["source_key"]), esc(mark["display_value"])))
                if chart_type == "bar":
                    baseline = y_pos(0)
                    out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" rx="1" fill="%s" fill-opacity="0.88"/>' % (x - bar_width / 2, min(y, baseline), bar_width, max(0.5, abs(baseline - y)), color))
                    if panel.get("show_values"):
                        related_errors = [aux for aux in panel_aux if aux.get("parent") == mark["mark"] and aux.get("mark_type") == "error_bar"]
                        error_top = min([y_pos(aux["upper"]) for aux in related_errors if y_pos(aux["upper"]) is not None] or [y])
                        error_bottom = max([y_pos(aux["lower"]) for aux in related_errors if y_pos(aux["lower"]) is not None] or [y])
                        label_y = min(y - 8, error_top - 8) if mark["y"] >= 0 else max(y + 17, error_bottom + 17)
                        out.append(text(x, label_y, mark["display_value"], font_style.get("value_size", 11), "middle"))
                elif chart_type in {"line", "scatter"}:
                    out.append('<circle cx="%.2f" cy="%.2f" r="4.2" fill="%s" stroke="#FFFFFF" stroke-width="0.8"/>' % (x, y, color))
                    if panel.get("show_values"):
                        value_size = font_style.get("value_size", 11)
                        value_width = _text_width(mark["display_value"], value_size, font_info)
                        label_x, anchor = x + 7, "start"
                        if label_x + value_width > plot_right - 2:
                            label_x, anchor = x - 7, "end"
                        if (anchor == "end" and label_x - value_width < plot_left + 2) or (anchor == "start" and label_x + value_width > plot_right - 2):
                            raise ValueError("A complete data label cannot fit the plotting area; increase panel width or disable optional data labels rather than clip a numeric value")
                        out.append(text(label_x, y - 7, mark["display_value"], value_size, anchor))
                elif chart_type == "box" and isinstance(mark.get("box"), dict):
                    box = mark["box"]
                    q1_y, q3_y = y_pos(box["q1"]), y_pos(box["q3"])
                    median_y, low_y, high_y = y_pos(box["median"]), y_pos(box["whisker_low"]), y_pos(box["whisker_high"])
                    out.append('<g fill="%s" fill-opacity="0.28" stroke="%s" stroke-width="1.5">' % (color, color))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x, low_y, x, high_y))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x - bar_width / 4, low_y, x + bar_width / 4, low_y))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x - bar_width / 4, high_y, x + bar_width / 4, high_y))
                    out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f"/>' % (x - bar_width / 2, min(q1_y, q3_y), bar_width, max(0.5, abs(q3_y - q1_y))))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke-width="2.4"/>' % (x - bar_width / 2, median_y, x + bar_width / 2, median_y))
                    out.append('</g>')
                elif chart_type == "heatmap":
                    cell_width = plot_width / max(1, len(categories))
                    cell_height = plot_height / max(1, len(series))
                    y_row = plot_top + s_index * cell_height
                    fraction = (mark["y"] - panel_map["y_min"]) / (panel_map["y_max"] - panel_map["y_min"]) if panel_map["y_max"] != panel_map["y_min"] else 0.5
                    fill = _color_mix(style.get("heatmap_colors", ["#FFFFFF", "#08306B"]), fraction)
                    out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="%s" stroke="#FFFFFF" stroke-width="1"/>' % (x - cell_width / 2, y_row, cell_width, cell_height, fill))
                    if panel.get("show_values"):
                        rgb = _hex_rgb(fill)
                        luminance = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
                        out.append(text(x, y_row + cell_height / 2 + 4, mark["display_value"], font_style.get("value_size", 11), "middle", 'fill="%s"' % ("#FFFFFF" if luminance < 0.55 else "#17202A")))
                if mark.get("significance"):
                    out.append(text(x, y - 23, mark["significance"], font_style.get("legend_size", 14), "middle", 'font-weight="700"'))
                out.append('<title>%s</title>' % esc("%s; %s row %s column %s" % (mark["mark"], mark["table"], mark["row"], mark["column"])))
                out.append('</g>')
                rendered_ids.append(mark["mark"])
        out.append('</g><g id="%s-error-and-outliers">' % esc(panel["panel_id"]))
        for mark in panel_aux:
            if mark["mark_type"] == "error_bar":
                parent = mark_lookup.get(mark.get("parent"))
                if not parent:
                    continue
                x = x_pos(parent["x"], parent["series_id"])
                low_y, high_y = y_pos(mark.get("lower")), y_pos(mark.get("upper"))
                if low_y is None or high_y is None:
                    continue
                out.append('<g id="%s" data-source-key="%s" stroke="%s" stroke-width="%s" fill="none">' % (esc(mark["mark"]), esc(mark["source_key"]), series_colors.get(parent["series_id"], colors[0]), style["lines"].get("error_width", 1.3)))
                out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x, low_y, x, high_y))
                out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x - 4, low_y, x + 4, low_y))
                out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x - 4, high_y, x + 4, high_y))
                out.append('</g>')
                rendered_ids.append(mark["mark"])
            elif mark["mark_type"] == "box_outlier":
                parent = mark_lookup.get(mark.get("parent"))
                x = x_pos(parent["x"], parent["series_id"])
                y = y_pos(mark["y"])
                out.append('<circle id="%s" data-source-key="%s" cx="%.2f" cy="%.2f" r="3.1" fill="none" stroke="%s" stroke-width="1.4"/>' % (esc(mark["mark"]), esc(mark["source_key"]), x, y, series_colors.get(parent["series_id"], colors[0])))
                rendered_ids.append(mark["mark"])
        out.append('</g>')

        out.append('<g id="%s-legend" font-size="%s">' % (esc(panel["panel_id"]), font_style.get("legend_size", 14)))
        if chart_type == "heatmap":
            row_label_x = plot_left - 10
            for s_index, entry in enumerate(series):
                row_y = plot_top + (s_index + 0.5) * plot_height / max(1, len(series)) + 4
                out.append(text(row_label_x, row_y, entry.get("name"), font_style.get("tick_size", 13), "end"))
            bar_x = plot_right + 18
            bar_width = 12
            for index in range(60):
                fraction = index / 59.0
                y_fragment = plot_bottom - (index + 1) * plot_height / 60
                out.append('<rect x="%.2f" y="%.2f" width="%d" height="%.2f" fill="%s"/>' % (bar_x, y_fragment, bar_width, plot_height / 60 + 0.3, _color_mix(style.get("heatmap_colors", ["#FFFFFF", "#08306B"]), fraction)))
            for tick in panel_map["y_ticks"]:
                if panel_map["y_min"] <= tick["value"] <= panel_map["y_max"]:
                    y = y_pos(tick["value"])
                    out.append(text(bar_x + bar_width + 5, y + 4, tick["label"], font_style.get("value_size", 11), "start"))
            colorbar_label_x = bar_x + bar_width + 58
            colorbar_label_y = (plot_top + plot_bottom) / 2
            out.append(text(colorbar_label_x, colorbar_label_y, panel.get("color_label") or panel.get("y_label"), font_style.get("value_size", 11), "middle", 'transform="rotate(-90 %.2f %.2f)"' % (colorbar_label_x, colorbar_label_y)))
        elif legend_layout is None:
            legend_width = panel_width - 50
            entry_width = max(110, min(240, legend_width / max(1, len(series))))
            for index, entry in enumerate(series):
                item_x = plot_left + (index % 4) * entry_width
                item_y = cell_y + (51 if len(panels) > 1 else 26) + (index // 4) * 23
                color = series_colors.get(entry.get("series_id"), colors[index % len(colors)])
                out.append('<g id="legend-%s-%s"><rect x="%.2f" y="%.2f" width="14" height="10" fill="%s" fill-opacity="0.88"/>' % (esc(panel["panel_id"]), esc(entry.get("series_id")), item_x, item_y - 10, color))
                out.append(text(item_x + 20, item_y, entry.get("name"), font_style.get("legend_size", 14), "start"))
                out.append('</g>')
        else:
            legend_size = font_style.get("legend_size", 14)
            for item in legend_layout["entries"]:
                entry = series[item["index"]]
                color = series_colors.get(entry.get("series_id"), colors[item["index"] % len(colors)])
                item_x, item_y = item["x"], item["y"]
                out.append('<g id="legend-%s-%s"><rect x="%.2f" y="%.2f" width="14" height="10" fill="%s" fill-opacity="0.88"/>' % (esc(panel["panel_id"]), esc(entry.get("series_id")), item_x, item_y - 10, color))
                out.append('<text x="%.2f" y="%.2f" font-size="%s" text-anchor="start" data-full-label="%s">' % (item_x + 20, item_y, legend_size, esc(entry.get("name"))))
                for line_index, line in enumerate(item["lines"]):
                    out.append('<tspan x="%.2f" y="%.2f">%s</tspan>' % (item_x + 20, item_y + line_index * (legend_size + 2), esc(line)))
                out.append('</text></g>')
        out.append('</g>')
        note_parts = list(panel_map.get("annotation_notes", []))
        out.append('<g id="%s-annotation-notes">' % esc(panel["panel_id"]))
        for note_index, note in enumerate(note_parts):
            out.append(text(plot_left, plot_bottom + (108 if rotate else 79) + note_index * 18, note, 11, "start", 'fill="#4B5563"'))
        out.append('</g></g>')

    out.append('<g id="layer-caption" font-family="%s" fill="#374151">' % family)
    caption = spec.get("caption") or "Editable source: figure.svg. Every plotted value is indexed in data_map.json; annotation decisions: annotation_check.json."
    out.append(text(outer_left, height - 30, caption, 12, "start"))
    out.append('</g></svg>')
    svg = "\n".join(out) + "\n"
    expected_ids = [entry["mark"] for entry in data_map["marks"]] + [entry["mark"] for entry in data_map["auxiliary_marks"]]
    return svg, {
        "width_px": width, "height_px": height, "viewBox": "0 0 %d %d" % (width, height),
        "expected_data_ids": expected_ids, "rendered_data_ids": rendered_ids,
        "missing_data_ids": sorted(set(expected_ids) - set(rendered_ids)),
        "unexpected_data_ids": sorted(set(rendered_ids) - set(expected_ids)),
        "duplicate_rendered_ids": sorted({item for item in rendered_ids if rendered_ids.count(item) > 1}),
        "rendered_count": len(rendered_ids), "expected_count": len(expected_ids),
        "tick_ids": tick_ids, "layout": panel_layouts,
        "legend_layouts": legend_layout_audits,
        "layout_issues": [dict(issue, panel=report["panel"]) for report in legend_layout_audits for issue in report["issues"]],
        "status": "pass" if set(expected_ids) == set(rendered_ids) and len(rendered_ids) == len(set(rendered_ids)) and all(report["status"] == "pass" for report in legend_layout_audits) else "fail"
    }
