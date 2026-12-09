import html
import math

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
    panel_layouts = {}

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
                if chart_type == "bar":
                    inner = slot * 0.72
                    s_index = series_ids.index(series_id) if series_id in series_ids else 0
                    return plot_left + index * slot + (slot - inner) / 2 + (s_index + 0.5) * inner / max(1, len(series_ids))
                return plot_left + (index + 0.5) * slot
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
                        out.append(text(x + 7, y - 7, mark["display_value"], font_style.get("value_size", 11), "start"))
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
        else:
            legend_width = panel_width - 50
            entry_width = max(110, min(240, legend_width / max(1, len(series))))
            for index, entry in enumerate(series):
                item_x = plot_left + (index % 4) * entry_width
                item_y = cell_y + (51 if len(panels) > 1 else 26) + (index // 4) * 23
                color = series_colors.get(entry.get("series_id"), colors[index % len(colors)])
                out.append('<g id="legend-%s-%s"><rect x="%.2f" y="%.2f" width="14" height="10" fill="%s" fill-opacity="0.88"/>' % (esc(panel["panel_id"]), esc(entry.get("series_id")), item_x, item_y - 10, color))
                out.append(text(item_x + 20, item_y, entry.get("name"), font_style.get("legend_size", 14), "start"))
                out.append('</g>')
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
        "status": "pass" if set(expected_ids) == set(rendered_ids) and len(rendered_ids) == len(set(rendered_ids)) else "fail"
    }
