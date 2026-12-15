import html
import math
from collections import Counter

from .layout import TextMeasurer, measure_figure
from .util import as_float, quote_cell


def esc(value):
    return html.escape(quote_cell(value), quote=True)


def text(x, y, value, size=14, anchor="start", extra=""):
    return '<text x="%.2f" y="%.2f" font-size="%s" text-anchor="%s" %s>%s</text>' % (x, y, size, anchor, extra, esc(value))


def block_text(block, extra="", halo=False):
    """Emit real editable text, retaining the complete unwrapped source string."""
    size = block.get("size", 14)
    attrs = [
        'x="%.2f"' % block["x"], 'y="%.2f"' % block["y"],
        'font-size="%s"' % size, 'text-anchor="%s"' % block.get("anchor", "start"),
        'data-full-label="%s"' % esc(block.get("value", "")), 'xml:space="preserve"',
    ]
    rotation = block.get("rotation", 0)
    if rotation:
        attrs.append('transform="rotate(%s %.2f %.2f)"' % (rotation, block["x"], block["y"]))
    lines = block.get("lines") or [""]
    line_height = TextMeasurer.line_height(size)

    def emit(attributes):
        result = ["<text %s>" % " ".join(attributes)]
        if len(lines) > 1:
            result.append("<title>%s</title>" % esc(block.get("value", "")))
        for index, line in enumerate(lines):
            result.append('<tspan x="%.2f" y="%.2f">%s</tspan>' %
                          (block["x"], block["y"] + index * line_height, esc(line)))
        result.append("</text>")
        return "".join(result)

    if halo:
        # A separate fill-none halo is supported consistently by CairoSVG, browsers,
        # and PyMuPDF (some SVG rasterizers ignore paint-order on a single text node).
        halo_attrs = attrs + ['fill="none"', 'stroke="#FFFFFF"', 'stroke-width="2.2"',
                              'stroke-opacity="0.78"', 'stroke-linejoin="round"',
                              'paint-order="stroke fill"', 'aria-hidden="true"']
        main_attrs = attrs + ['stroke="none"', 'paint-order="stroke fill"']
        if extra:
            main_attrs.append(extra)
        return '<g class="annotation-text-halo">%s%s</g>' % (emit(halo_attrs), emit(main_attrs))
    if extra:
        attrs.append(extra)
    return emit(attrs)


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


def _intersection_area(left, right):
    width = max(0.0, min(left["right"], right["right"]) - max(left["left"], right["left"]))
    height = max(0.0, min(left["bottom"], right["bottom"]) - max(left["top"], right["top"]))
    return width * height


def _segment_rect_overlap(bounds, reservation):
    """Liang-Barsky clipping: approximate text/stroke collision by clipped length."""
    x1, y1, x2, y2 = reservation["segment"]
    padding = max(0.0, float(reservation.get("padding", 1.0)))
    left, right = bounds["left"] - padding, bounds["right"] + padding
    top, bottom = bounds["top"] - padding, bounds["bottom"] + padding
    dx, dy = x2 - x1, y2 - y1
    enter, leave = 0.0, 1.0
    for direction, distance in ((-dx, x1 - left), (dx, right - x1),
                                (-dy, y1 - top), (dy, bottom - y1)):
        if abs(direction) <= 1e-12:
            if distance < 0:
                return 0.0
            continue
        ratio = distance / direction
        if direction < 0:
            enter = max(enter, ratio)
        else:
            leave = min(leave, ratio)
        if enter > leave:
            return 0.0
    clipped_length = math.hypot(dx, dy) * max(0.0, leave - enter)
    return clipped_length * max(1.0, 2.0 * padding)


def _reservation_overlap(bounds, reservation):
    if "segment" in reservation:
        return _segment_rect_overlap(bounds, reservation)
    return _intersection_area(bounds, reservation)


def _outside_area(bounds, allowed):
    width = bounds["right"] - bounds["left"]
    height = bounds["bottom"] - bounds["top"]
    inside_width = max(0.0, min(bounds["right"], allowed["right"]) - max(bounds["left"], allowed["left"]))
    inside_height = max(0.0, min(bounds["bottom"], allowed["bottom"]) - max(bounds["top"], allowed["top"]))
    return max(0.0, width * height - inside_width * inside_height)


def _position_bounds(left, top, right, bottom, padding=0.0):
    return {"left": left - padding, "top": top - padding,
            "right": right + padding, "bottom": bottom + padding}


def _inflated(bounds, padding=1.2):
    return _position_bounds(bounds["left"], bounds["top"], bounds["right"], bounds["bottom"], padding)


def _reserve_annotation(reserved, block):
    reserved.append(_inflated(block["bounds"]))


def _candidate(measurer, value, lines, size, x, y, anchor="middle"):
    return measurer.block(value, 0, size, x, y, anchor, lines=lines)


def _choose_candidate(measurer, value, lines, size, candidates, allowed, reserved,
                      mandatory=False):
    """Return the first clear candidate, or the least damaging mandatory fallback."""
    scored = []
    for order, (x, y, anchor) in enumerate(candidates):
        block = _candidate(measurer, value, lines, size, x, y, anchor)
        bounds = _inflated(block["bounds"])
        outside = _outside_area(bounds, allowed)
        overlap = sum(_reservation_overlap(bounds, other) for other in reserved)
        score = outside * 1000 + overlap * 20 + order * 0.01
        scored.append((score, block))
        if outside <= 0.01 and overlap <= 0.01:
            return block, True
    if not scored:
        return None, False
    if mandatory:
        return min(scored, key=lambda item: item[0])[1], False
    return None, False


def _fit_cell_significance(measurer, value, requested_size, cell, reserve_value, value_size):
    """Fit mandatory cell text by wrapping and modest shrinking, never by truncation."""
    attempts = [reserve_value]
    if reserve_value:
        attempts.append(False)  # an optional value may yield the whole cell
    last = None
    for reserve in attempts:
        top = cell["top"] + 3.0
        bottom = cell["top"] + cell["height"] / 2.0 - 2.0 if reserve else cell["bottom"] - 3.0
        for size in [max(4.0, requested_size - step) for step in range(0, max(1, int(requested_size - 3)))]:
            lines = measurer.wrap(value, max(1.0, cell["width"] - 5.0), size)
            line_height = measurer.line_height(size)
            actual_height = max(0.0, len(lines) - 1) * line_height + size * 1.30
            available = max(1.0, bottom - top)
            y = top + max(0.0, (available - actual_height) / 2.0) + size
            block = _candidate(measurer, value, lines, size, (cell["left"] + cell["right"]) / 2.0, y)
            last = (block, reserve, _outside_area(block["bounds"], cell) <= 0.01)
            if actual_height <= available + 0.01 and last[2]:
                return last
    return last or (None, reserve_value, False)


def render_figure(spec, data_map, style, font_info):
    canvas = style["canvas"]
    font_style = style["fonts"]
    colors = style["colors"]
    panel_maps = {panel["panel_id"]: panel for panel in data_map.get("panels", [])}
    panels = [panel for panel in spec.get("panels", []) if panel.get("panel_id") in panel_maps]
    if not panels:
        raise ValueError("No renderable panels in data_map")

    plan = measure_figure(spec, data_map, style, font_info)
    layout_by_id = {entry["panel"]: entry for entry in plan["panels"]}
    width, height = plan["width"], plan["height"]
    outer_left = plan["effective_canvas"]["margin_left"]
    measurer = TextMeasurer(font_info)
    layout_warnings = plan["layout_warnings"]

    def warn(code, message, panel=None, **detail):
        item = {"code": code, "message": message}
        if panel is not None:
            item["panel"] = panel
        item.update(detail)
        if item not in layout_warnings:
            layout_warnings.append(item)

    family = esc(font_info["font_family_svg"])
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" aria-labelledby="figure-title figure-desc">' % (width, height, width, height),
        '<title id="figure-title">%s</title>' % esc(spec.get("title") or "Source-bound scientific chart"),
        '<desc id="figure-desc">Editable scientific chart. Numeric values and source locators are in data_map.json.</desc>',
        '<metadata>source_map=data_map.json; numeric_rendering=precalculated; text_editable=true</metadata>',
        '<g id="layer-background"><rect x="0" y="0" width="100%%" height="100%%" fill="%s"/></g>' % esc(style.get("export", {}).get("background", "#FFFFFF")),
        '<g id="layer-root-title" font-family="%s" fill="#17202A">' % family,
    ]
    if plan.get("root_title"):
        out.append(block_text(plan["root_title"], 'font-weight="600"'))
    out.append("</g>")
    rendered_ids, tick_ids = [], []
    panel_layouts, panel_bounds, legend_audits = {}, {}, []
    caption_bounds = plan["caption"]["bounds"]

    for p_index, panel in enumerate(panels):
        panel_id = panel["panel_id"]
        panel_map = panel_maps[panel_id]
        layout = layout_by_id[panel_id]
        cell_x, cell_y = layout["cell"]["x"], layout["cell"]["y"]
        plot_left, plot_top = layout["plot_left"], layout["plot_top"]
        plot_right, plot_bottom = layout["plot_right"], layout["plot_bottom"]
        plot_width, plot_height = layout["plot_width"], layout["plot_height"]
        panel_layouts[panel_id] = [plot_left, plot_top, plot_right, plot_bottom]
        panel_bounds[panel_id] = {"plot": layout["bounds"], "cell": layout["cell"],
                                  "content": layout["content_bounds"]}
        panel_marks = [mark for mark in data_map["marks"] if mark["panel"] == panel_id]
        panel_aux = [mark for mark in data_map["auxiliary_marks"] if mark.get("panel") == panel_id]
        mark_lookup = {mark["mark"]: mark for mark in panel_marks}
        series = panel.get("series", [])
        series_ids = [entry.get("series_id") for entry in series]
        series_colors = {entry.get("series_id"): colors[index % len(colors)] for index, entry in enumerate(series)}
        categories = panel_map.get("categories", [])
        category_index = {quote_cell(value): index for index, value in enumerate(categories)}
        chart_type = panel["chart_type"]
        value_size = font_style.get("value_size", 11)
        significance_size = font_style.get("legend_size", 14)

        def y_pos(value):
            return _scaled(value, panel_map["y_min"], panel_map["y_max"], plot_bottom, plot_top,
                           panel_map.get("y_scale", "linear"))

        def x_pos(value, series_id=None):
            if panel_map.get("x_kind") == "numeric":
                number = as_float(value)
                domain = panel_map["x_domain"]
                return _scaled(number, domain[0], domain[1], plot_left, plot_right,
                               panel_map.get("x_scale", "linear"))
            index = category_index.get(quote_cell(value), 0)
            slot = plot_width / max(1, len(categories))
            if chart_type == "bar" or (chart_type == "box" and len(series) > 1):
                inner = slot * 0.72
                s_index = series_ids.index(series_id) if series_id in series_ids else 0
                return plot_left + index * slot + (slot - inner) / 2 + (s_index + 0.5) * inner / max(1, len(series_ids))
            return plot_left + (index + 0.5) * slot

        out.append('<g id="%s" font-family="%s" fill="#17202A">' % (esc(panel_id), family))
        out.append('<g id="%s-title">' % esc(panel_id))
        if layout.get("title"):
            title_extra = 'font-weight="%s"' % ("600" if panel.get("title") else "700")
            out.append(block_text(layout["title"], title_extra))
        out.append('</g><g id="%s-grid" stroke="#DDE3EA" stroke-width="%s">' %
                   (esc(panel_id), style["lines"].get("grid_width", 0.6)))
        for tick in panel_map["y_ticks"]:
            if chart_type == "heatmap":
                continue
            y = y_pos(tick["value"])
            if y is None:
                continue
            out.append('<g id="%s">' % esc(tick["tick"]))
            out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' %
                       (plot_left, y, plot_right, y))
            out.append('</g>')
            tick_ids.append(tick["tick"])
        out.append('</g><g id="%s-axes" stroke="#263238" stroke-width="%s" fill="none">' %
                   (esc(panel_id), style["lines"].get("axis_width", 1.2)))
        out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' %
                   (plot_left, plot_top, plot_left, plot_bottom))
        out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' %
                   (plot_left, plot_bottom, plot_right, plot_bottom))
        out.append('</g><g id="%s-tick-labels">' % esc(panel_id))
        for tick in layout["y_ticks"]:
            out.append(block_text(tick["text"], 'data-tick-id="%s"' % esc(tick["tick"])))
        for tick in layout["x_ticks"]["entries"]:
            out.append(block_text(tick["text"], 'data-tick-id="%s" data-tick-x="%.2f"' %
                                  (esc(tick["tick"]), tick["tick_x"])))
            if tick["tick"] not in tick_ids:
                tick_ids.append(tick["tick"])
        out.append('</g><g id="%s-axis-labels">' % esc(panel_id))
        out.append(block_text(layout["x_axis"]))
        out.append(block_text(layout["y_axis"]))
        out.append('</g>')

        out.append('<g id="%s-connectors" fill="none" stroke-linecap="round">' % esc(panel_id))
        if chart_type == "line":
            for segment in [entry for entry in panel_aux if entry["mark_type"] == "line_segment"]:
                left_mark = mark_lookup.get(segment["parents"][0])
                right_mark = mark_lookup.get(segment["parents"][1])
                if not left_mark or not right_mark:
                    continue
                x1 = x_pos(left_mark["x"], left_mark["series_id"])
                x2 = x_pos(right_mark["x"], right_mark["series_id"])
                y1, y2 = y_pos(left_mark["y"]), y_pos(right_mark["y"])
                if None not in (x1, x2, y1, y2):
                    out.append('<line id="%s" data-source-key="%s" x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="%s"/>' %
                               (esc(segment["mark"]), esc(segment.get("source_key")), x1, y1, x2, y2,
                                series_colors.get(segment["series_id"], colors[0]), style["lines"].get("mark_width", 2.0)))
                    rendered_ids.append(segment["mark"])
        out.append('</g><g id="%s-marks">' % esc(panel_id))

        # Geometry and annotation anchors are collected before any annotation text is
        # emitted.  Errors/outliers therefore always sit below the text halo layer.
        annotation_records = {}
        for s_index, entry in enumerate(series):
            series_id = entry.get("series_id")
            own_marks = [mark for mark in panel_marks if mark.get("series_id") == series_id]
            color = series_colors.get(series_id, colors[s_index % len(colors)])
            slot = plot_width / max(1, len(categories))
            if chart_type == "bar":
                bar_width = slot * 0.72 / max(1, len(series)) * 0.88
            elif chart_type == "box" and len(series) > 1:
                # Both center and divided width come from the same series slot.
                bar_width = min(55.0, slot * 0.72 / max(1, len(series)) * 0.88)
            else:
                bar_width = min(55.0, slot * 0.45)
            for mark in own_marks:
                x = x_pos(mark.get("x"), series_id)
                y = y_pos(mark.get("y"))
                if x is None or (y is None and chart_type != "box"):
                    continue
                record = {"mark": mark, "x": x, "y": y, "series_index": s_index,
                          "bar_width": bar_width}
                annotation_records[mark["mark"]] = record
                out.append('<g id="%s" data-source-key="%s" data-value="%s">' %
                           (esc(mark["mark"]), esc(mark.get("source_key")), esc(mark.get("display_value"))))
                if chart_type == "bar":
                    baseline = y_pos(0)
                    if baseline is None:
                        baseline = plot_bottom
                    out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" rx="1" fill="%s" fill-opacity="0.88"/>' %
                               (x - bar_width / 2, min(y, baseline), bar_width,
                                max(0.5, abs(baseline - y)), color))
                elif chart_type in {"line", "scatter"}:
                    out.append('<circle cx="%.2f" cy="%.2f" r="4.2" fill="%s" stroke="#FFFFFF" stroke-width="0.8"/>' %
                               (x, y, color))
                elif chart_type == "box" and isinstance(mark.get("box"), dict):
                    box = mark["box"]
                    q1_y, q3_y = y_pos(box.get("q1")), y_pos(box.get("q3"))
                    median_y = y_pos(box.get("median"))
                    low_y, high_y = y_pos(box.get("whisker_low")), y_pos(box.get("whisker_high"))
                    if None in (q1_y, q3_y, median_y, low_y, high_y):
                        out.append('<title>%s</title>' % esc("%s; incomplete box geometry" % mark["mark"]))
                        out.append('</g>')
                        continue
                    record.update({"box_top": high_y, "box_bottom": low_y})
                    out.append('<g fill="%s" fill-opacity="0.28" stroke="%s" stroke-width="1.5">' % (color, color))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x, low_y, x, high_y))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' %
                               (x - bar_width / 4, low_y, x + bar_width / 4, low_y))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' %
                               (x - bar_width / 4, high_y, x + bar_width / 4, high_y))
                    out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f"/>' %
                               (x - bar_width / 2, min(q1_y, q3_y), bar_width, max(0.5, abs(q3_y - q1_y))))
                    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke-width="2.4"/>' %
                               (x - bar_width / 2, median_y, x + bar_width / 2, median_y))
                    out.append('</g>')
                elif chart_type == "heatmap":
                    cell_width = plot_width / max(1, len(categories))
                    cell_height = plot_height / max(1, len(series))
                    y_row = plot_top + s_index * cell_height
                    fraction = ((mark["y"] - panel_map["y_min"]) / (panel_map["y_max"] - panel_map["y_min"])
                                if panel_map["y_max"] != panel_map["y_min"] else 0.5)
                    fill = _color_mix(style.get("heatmap_colors", ["#FFFFFF", "#08306B"]), fraction)
                    out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="%s" stroke="#FFFFFF" stroke-width="1"/>' %
                               (x - cell_width / 2, y_row, cell_width, cell_height, fill))
                    record.update({"cell": {"left": x - cell_width / 2, "top": y_row,
                                            "right": x + cell_width / 2, "bottom": y_row + cell_height,
                                            "width": cell_width, "height": cell_height},
                                   "fill": fill})
                full_title = "%s; value=%s; %s row %s column %s" % (
                    mark["mark"], mark.get("display_value"), mark.get("table"),
                    mark.get("row"), mark.get("column"))
                out.append('<title>%s</title>' % esc(full_title))
                out.append('</g>')
                rendered_ids.append(mark["mark"])
        out.append('</g><g id="%s-error-and-outliers">' % esc(panel_id))
        for mark in panel_aux:
            if mark["mark_type"] == "error_bar":
                parent = mark_lookup.get(mark.get("parent"))
                if not parent:
                    continue
                x = x_pos(parent["x"], parent["series_id"])
                low_y, high_y = y_pos(mark.get("lower")), y_pos(mark.get("upper"))
                if None in (x, low_y, high_y):
                    continue
                out.append('<g id="%s" data-source-key="%s" stroke="%s" stroke-width="%s" fill="none">' %
                           (esc(mark["mark"]), esc(mark.get("source_key")),
                            series_colors.get(parent["series_id"], colors[0]), style["lines"].get("error_width", 1.3)))
                out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x, low_y, x, high_y))
                out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x - 4, low_y, x + 4, low_y))
                out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x - 4, high_y, x + 4, high_y))
                out.append('</g>')
                rendered_ids.append(mark["mark"])
                if parent["mark"] in annotation_records:
                    annotation_records[parent["mark"]].update({"error_top": min(low_y, high_y),
                                                               "error_bottom": max(low_y, high_y)})
            elif mark["mark_type"] == "box_outlier":
                parent = mark_lookup.get(mark.get("parent"))
                if not parent:
                    continue
                x = x_pos(parent["x"], parent["series_id"])
                y = y_pos(mark.get("y"))
                if None in (x, y):
                    continue
                out.append('<circle id="%s" data-source-key="%s" cx="%.2f" cy="%.2f" r="3.1" fill="none" stroke="%s" stroke-width="1.4"/>' %
                           (esc(mark["mark"]), esc(mark.get("source_key")), x, y,
                            series_colors.get(parent["series_id"], colors[0])))
                rendered_ids.append(mark["mark"])
                if parent["mark"] in annotation_records:
                    record = annotation_records[parent["mark"]]
                    record["outlier_top"] = min(record.get("outlier_top", y), y)
                    record["outlier_bottom"] = max(record.get("outlier_bottom", y), y)
        out.append('</g>')

        # Heatmap row labels and colorbar are structural labels, not optional cell text.
        out.append('<g id="%s-legend" font-size="%s">' % (esc(panel_id), font_style.get("legend_size", 14)))
        if chart_type == "heatmap":
            for block in layout["heat_rows"]:
                out.append(block_text(block))
            colorbar = layout["heat_colorbar"]
            bar_x, bar_width = colorbar["bar_x"], colorbar["bar_width"]
            for index in range(60):
                fraction = index / 59.0
                y_fragment = plot_bottom - (index + 1) * plot_height / 60
                out.append('<rect x="%.2f" y="%.2f" width="%s" height="%.2f" fill="%s"/>' %
                           (bar_x, y_fragment, bar_width, plot_height / 60 + 0.3,
                            _color_mix(style.get("heatmap_colors", ["#FFFFFF", "#08306B"]), fraction)))
            for tick in colorbar["ticks"]:
                out.append(block_text(tick["text"], 'data-tick-id="%s"' % esc(tick["tick"])))
            out.append(block_text(colorbar["title"]))
        else:
            for item in layout["legend"]["entries"]:
                entry = series[item["index"]]
                color = series_colors.get(entry.get("series_id"), colors[item["index"] % len(colors)])
                out.append('<g id="legend-%s-%s"><rect x="%.2f" y="%.2f" width="14" height="10" fill="%s" fill-opacity="0.88"/>' %
                           (esc(panel_id), esc(entry.get("series_id")), item["x"], item["y"] - 10, color))
                out.append(block_text(item["text"]))
                out.append('</g>')
        out.append('</g>')
        out.append('<g id="%s-annotation-notes">' % esc(panel_id))
        for block in layout["notes"]:
            out.append(block_text(block, 'fill="#4B5563"'))
        out.append('</g>')

        out.append('<g id="%s-annotations">' % esc(panel_id))
        reserved = [caption_bounds, layout["x_axis"]["bounds"], layout["y_axis"]["bounds"]]
        if plan.get("root_title"):
            reserved.append(plan["root_title"]["bounds"])
        if layout.get("title"):
            reserved.append(layout["title"]["bounds"])
        reserved.extend(item["bounds"] for item in layout["legend"]["entries"])
        reserved.extend(item["text"]["bounds"] for item in layout["x_ticks"]["entries"])
        reserved.extend(item["text"]["bounds"] for item in layout["y_ticks"])
        reserved.extend(block["bounds"] for block in layout["notes"])
        if chart_type == "heatmap":
            reserved.extend(block["bounds"] for block in layout["heat_rows"])
            reserved.append(layout["heat_colorbar"]["bounds"])
        # A label may use canvas space around its own panel, but must not enter
        # another panel's measured content region.
        reserved.extend(other["content_bounds"] for other_id, other in layout_by_id.items() if other_id != panel_id)
        # Text-only reservations are insufficient: labels must also avoid the
        # actual scientific marks and error/outlier geometry below them.
        for record in annotation_records.values():
            x, y, half_width = record["x"], record["y"], record["bar_width"] / 2.0
            if chart_type == "bar":
                baseline = y_pos(0)
                if baseline is None:
                    baseline = plot_bottom
                reserved.append(_position_bounds(x - half_width, min(y, baseline), x + half_width, max(y, baseline), 2.0))
            elif chart_type in {"line", "scatter"}:
                reserved.append(_position_bounds(x - 5.2, y - 5.2, x + 5.2, y + 5.2, 1.2))
                if "error_top" in record or "error_bottom" in record:
                    reserved.append(_position_bounds(x - 5.0, record.get("error_top", y), x + 5.0, record.get("error_bottom", y), 1.5))
            elif chart_type == "box" and "box_top" in record:
                top = min(record["box_top"], record.get("outlier_top", record["box_top"]))
                bottom = max(record["box_bottom"], record.get("outlier_bottom", record["box_bottom"]))
                reserved.append(_position_bounds(x - half_width, top, x + half_width, bottom, 2.0))
        if chart_type == "line":
            for segment in (item for item in panel_aux if item["mark_type"] == "line_segment"):
                parents = segment.get("parents") or []
                if len(parents) != 2:
                    continue
                left_mark, right_mark = mark_lookup.get(parents[0]), mark_lookup.get(parents[1])
                if not left_mark or not right_mark:
                    continue
                x1 = x_pos(left_mark["x"], left_mark["series_id"])
                x2 = x_pos(right_mark["x"], right_mark["series_id"])
                y1, y2 = y_pos(left_mark["y"]), y_pos(right_mark["y"])
                if None not in (x1, x2, y1, y2):
                    reserved.append({"segment": (x1, y1, x2, y2),
                                     "padding": style["lines"].get("mark_width", 2.0) / 2.0 + 1.2})
        canvas_allowed = {"left": 3.0, "top": 3.0, "right": width - 3.0, "bottom": height - 3.0}
        plot_allowed = {"left": plot_left + 2, "top": plot_top + 2,
                        "right": plot_right - 2, "bottom": plot_bottom - 2}

        def emit_optional_warning(mark, kind="value"):
            required = bool(panel.get("values_required"))
            warn("required_label_suppressed" if required else "optional_label_suppressed",
                 "%s %s label had no non-overlapping candidate; the full value remains in data-value/title/data_map." % ("Required" if required else "Optional", kind),
                 panel_id, mark=mark["mark"], value=mark.get("display_value"),
                 severity="action_required" if required else "advisory")

        for s_index, entry in enumerate(series):
            series_id = entry.get("series_id")
            own_marks = [mark for mark in panel_marks if mark.get("series_id") == series_id]
            for mark in own_marks:
                record = annotation_records.get(mark["mark"])
                if not record:
                    continue
                x, y = record["x"], record["y"]
                significance = mark.get("significance")
                if chart_type == "bar":
                    positive = as_float(mark.get("y")) is not None and mark.get("y") >= 0
                    extreme = min(y, record.get("error_top", y)) if positive else max(y, record.get("error_bottom", y))
                    value_block = None
                    if panel.get("show_values"):
                        base_y = extreme - 8 if positive else extreme + 17
                        candidates = []
                        for lift in (0, 5, 12, 22):
                            for shift in (0, -8, 8, -16, 16):
                                candidates.append((x + shift, base_y - lift if positive else base_y + lift, "middle"))
                        value_block, _ = _choose_candidate(measurer, mark.get("display_value"),
                                                           [quote_cell(mark.get("display_value"))], value_size,
                                                           candidates, canvas_allowed, reserved)
                        if value_block is None:
                            emit_optional_warning(mark)
                        else:
                            out.append(block_text(value_block, 'data-value="%s"' % esc(mark.get("display_value")), halo=True))
                            _reserve_annotation(reserved, value_block)
                    if significance:
                        if positive:
                            edge = value_block["bounds"]["top"] if value_block else extreme - 4
                            base_y = edge - 7
                        else:
                            edge = value_block["bounds"]["bottom"] if value_block else extreme + 4
                            base_y = edge + significance_size + 5
                        candidates = [(x + shift, base_y - lift if positive else base_y + lift, "middle")
                                      for lift in (0, 5, 12) for shift in (0, -9, 9)]
                        block, clear = _choose_candidate(measurer, significance, [quote_cell(significance)],
                                                         significance_size, candidates, canvas_allowed, reserved,
                                                         mandatory=True)
                        if block:
                            out.append(block_text(block, 'data-significance="%s"' % esc(significance), halo=True))
                            _reserve_annotation(reserved, block)
                            if not clear:
                                warn("annotation_overlap", "Mandatory significance was placed at its least-overlapping measured candidate.",
                                     panel_id, mark=mark["mark"])
                elif chart_type == "box":
                    if significance:
                        # Box anchors come only from whisker_high and actual outliers,
                        # never from the scalar replicate/median y field.
                        box_top = record.get("box_top", plot_top)
                        top_anchor = min(box_top, record.get("outlier_top", box_top))
                        candidates = [(x + shift, top_anchor - 9 - lift, "middle")
                                      for lift in (0, 7, 15) for shift in (0, -10, 10)]
                        block, clear = _choose_candidate(measurer, significance, [quote_cell(significance)],
                                                         significance_size, candidates, canvas_allowed, reserved,
                                                         mandatory=True)
                        if block:
                            out.append(block_text(block, 'data-significance="%s"' % esc(significance), halo=True))
                            _reserve_annotation(reserved, block)
                            if not clear:
                                warn("annotation_overlap", "Box significance could not avoid all existing annotation rectangles.",
                                     panel_id, mark=mark["mark"])
                elif chart_type in {"line", "scatter"}:
                    show_value = bool(panel.get("show_values"))
                    full_lines = ([quote_cell(mark.get("display_value"))] if show_value else []) + ([quote_cell(significance)] if significance else [])
                    if full_lines:
                        top_anchor = min(y, record.get("error_top", y))
                        bottom_anchor = max(y, record.get("error_bottom", y))
                        candidates = [(x + 8, y - 7, "start"), (x - 8, y - 7, "end"),
                                      (x, top_anchor - 10, "middle"), (x, bottom_anchor + 19, "middle"),
                                      (x + 8, top_anchor - 7, "start"), (x - 8, top_anchor - 7, "end"),
                                      (x + 8, bottom_anchor + 19, "start"), (x - 8, bottom_anchor + 19, "end"),
                                      (x + 16, y + 4, "start"), (x - 16, y + 4, "end")]
                        block, clear = _choose_candidate(measurer, "\n".join(full_lines), full_lines,
                                                         value_size, candidates, plot_allowed, reserved)
                        if block is None and show_value and significance:
                            # The scientific significance is mandatory; only the optional
                            # numeric value may be omitted after both joint and separate tries.
                            block, clear = _choose_candidate(measurer, significance, [quote_cell(significance)],
                                                             significance_size, candidates, plot_allowed, reserved,
                                                             mandatory=True)
                            emit_optional_warning(mark)
                        elif block is None and show_value:
                            emit_optional_warning(mark)
                        elif block is None and significance:
                            block, clear = _choose_candidate(measurer, significance, [quote_cell(significance)],
                                                             significance_size, candidates, canvas_allowed, reserved,
                                                             mandatory=True)
                        if block:
                            if not clear:
                                warn("annotation_overlap", "A mandatory point significance used its least-overlapping measured candidate.",
                                     panel_id, mark=mark["mark"])
                            out.append(block_text(block, 'data-value="%s"' % esc(mark.get("display_value")), halo=True))
                            _reserve_annotation(reserved, block)
                elif chart_type == "heatmap":
                    cell = record.get("cell")
                    if not cell:
                        continue
                    significance_block = None
                    significance_uses_cell = False
                    if significance:
                        significance_block, reserve_value, fitted = _fit_cell_significance(
                            measurer, significance, significance_size, cell,
                            bool(panel.get("show_values")), value_size)
                        significance_uses_cell = bool(panel.get("show_values") and not reserve_value)
                        if not fitted:
                            warn("mandatory_cell_annotation_overflow",
                                 "Significance text exceeds its actual heatmap cell in the declared canvas; full text is preserved.",
                                 panel_id, mark=mark["mark"], bounds=significance_block["bounds"])
                        elif significance_uses_cell or significance_block["size"] < significance_size or len(significance_block.get("lines", [])) > 1:
                            warn("cell_annotation_shrunk",
                                 "Significance was wrapped/shrunk inside its actual cell; an optional value may be suppressed.",
                                 panel_id, mark=mark["mark"], severity="advisory")
                        out.append(block_text(significance_block, 'data-significance="%s"' % esc(significance), halo=True))
                    if panel.get("show_values") and not significance_uses_cell:
                        value_block = _candidate(measurer, mark.get("display_value"),
                                                 [quote_cell(mark.get("display_value"))], value_size,
                                                 x, cell["top"] + cell["height"] / 2 + (value_size * 0.75 if significance else 4))
                        fits = _outside_area(value_block["bounds"], cell) <= 0.01
                        if significance_block and _intersection_area(value_block["bounds"], significance_block["bounds"]) > 0.01:
                            fits = False
                        if fits:
                            rgb = _hex_rgb(record["fill"])
                            luminance = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
                            out.append(block_text(value_block,
                                                  'data-value="%s" fill="%s"' % (esc(mark.get("display_value")), "#FFFFFF" if luminance < 0.55 else "#17202A"),
                                                  halo=True))
                        else:
                            emit_optional_warning(mark, "cell-value")
                    elif panel.get("show_values") and significance_uses_cell:
                        emit_optional_warning(mark, "cell-value")
                elif significance:
                    block = _candidate(measurer, significance, [quote_cell(significance)], significance_size,
                                       x, (y if y is not None else plot_top) - 12)
                    out.append(block_text(block, 'data-significance="%s"' % esc(significance), halo=True))
        out.append('</g></g>')
        legend_audits.append({"panel": panel_id, "measurement": plan["text_measurement"],
                              "columns": layout["legend"]["columns"],
                              "adaptive": layout["legend"]["adaptive"],
                              "entry_count": len(layout["legend"]["entries"]),
                              "omitted_numeric_tick_ids": layout["x_ticks"]["omitted_tick_ids"],
                              "status": "pass"})

    out.append('<g id="layer-caption" font-family="%s" fill="#374151">' % family)
    out.append(block_text(plan["caption"]))
    out.append('</g></svg>')
    svg = "\n".join(out) + "\n"
    expected_ids = [entry["mark"] for entry in data_map["marks"]] + [entry["mark"] for entry in data_map["auxiliary_marks"]]
    counts = Counter(rendered_ids)
    mapping_status = "pass" if set(expected_ids) == set(rendered_ids) and len(rendered_ids) == len(set(rendered_ids)) else "fail"
    requested = plan["requested_canvas"]
    effective = plan["effective_canvas"]
    layout_advisories = [item for item in layout_warnings if item.get("severity") == "advisory"]
    layout_action_required = [item for item in layout_warnings if item.get("severity") != "advisory"]
    return svg, {
        "width_px": width, "height_px": height, "viewBox": "0 0 %d %d" % (width, height),
        "requested_width_px": plan["requested_width"], "requested_height_px": plan["requested_height"],
        "requested_canvas": requested, "effective_canvas": effective,
        "expected_data_ids": expected_ids, "rendered_data_ids": rendered_ids,
        "missing_data_ids": sorted(set(expected_ids) - set(rendered_ids)),
        "unexpected_data_ids": sorted(set(rendered_ids) - set(expected_ids)),
        "duplicate_rendered_ids": sorted(item for item, count in counts.items() if count > 1),
        "rendered_count": len(rendered_ids), "expected_count": len(expected_ids),
        "tick_ids": tick_ids, "layout": panel_layouts, "panel_bounds": panel_bounds,
        "legend_layout": {entry["panel"]: entry for entry in legend_audits},
        "legend_layouts": legend_audits, "text_measurement": plan["text_measurement"],
        "layout_warnings": layout_warnings,
        "layout_advisories": layout_advisories,
        "layout_action_required": layout_action_required,
        "layout_advisory_count": len(layout_advisories),
        "layout_status": "pass" if not layout_warnings else "warning",
        "layout_issues": list(layout_warnings),
        # Scientific/data mapping status is deliberately independent of estimates and
        # optional-label warnings.  verify.py may subsequently perform its own audit.
        "status": mapping_status,
    }
