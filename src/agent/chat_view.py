"""How the window shows the conversation: every message so far, in order, as one HTML page for the conversation
pane (a QTextBrowser, which reads a subset of HTML: tables for layout, inline styles).

  your messages      bubbles on the right, in a tint of the system's accent colour (a request written as a
                     document is shown as its Markdown)
  the AI's replies   bubbles on the left; a confirmed plan is green, with its job size, deck check, Details and
                     Run this (links the window follows: details:<n>, run:<n>)
  tool calls         small grey lines between the bubbles
  failures           a red line

The colours come from the window's palette, so the conversation reads well in light and dark mode.
"""

from __future__ import annotations

import html
import re

from PySide6.QtGui import QColor, QPalette, QTextDocument

from .plan_view import job_html

GREEN = "#2e7d32"  # a plan marked ready: the controller pill's green


def conversation_html(
    activity: list, plans: list, palette: QPalette, runnable: bool, planning: bool
) -> str:
    """`activity` is the conversation as (kind, text) pairs; `plans` the confirmed plans, one per "plan" entry, in
    order. `runnable`: a confirmed plan offers Run this (not on the demo deck). `planning`: the AI is still working."""
    base = palette.color(QPalette.Base)
    mine = _mix(base, palette.color(QPalette.Highlight), 0.25).name()
    bubbles = {  # kind -> (colour, on the right)
        "you": (mine, True),
        "you_doc": (mine, True),  # a request written as a document (an .md example)
        "ai": (palette.color(QPalette.AlternateBase).name(), False),
        "plan": (_mix(base, QColor(GREEN), 0.25).name(), False),
    }
    blocks, n = [], 0  # n: the confirmed plans shown so far
    for kind, text in activity:
        if kind in bubbles:
            if kind == "you":
                inner = html.escape(text).replace("\n", "<br>")
            else:
                inner = _markdown_html(text)
            if kind == "plan":
                inner += _plan_footer(plans[n], n, runnable)
                n += 1
            blocks.append(_bubble(inner, *bubbles[kind]))
        elif kind == "tool":
            blocks.append(
                f'<p style="color: gray; font-size: small; margin: 2px 10px">AI calls '
                f"<code>{html.escape(text)}</code></p>"
            )
        else:
            blocks.append(
                f'<p style="color: #c62828; margin: 6px 10px"><b>Planning failed:</b> '
                f"{html.escape(text)}</p>"
            )
    if planning:
        blocks.append(
            '<p style="color: gray; margin: 6px 10px"><i>AI is planning ...</i></p>'
        )
    return "".join(blocks)


def _plan_footer(result, n: int, runnable: bool) -> str:
    """Under a confirmed plan: its job size and deck check, then Details and (when it can run) Run this."""
    run = ""
    if runnable:
        run = (
            f'&nbsp;&nbsp; <a href="run:{n}" style="color: white; background-color: {GREEN}; '
            f'text-decoration: none; font-weight: 600">&nbsp; Run this ▶ &nbsp;</a>'
        )
    return (
        f'<p style="font-size: small">{job_html(result.spec, result.report)}</p>'
        f'<p align="right"><a href="details:{n}">Details</a>{run}</p>'
    )


def _mix(a: QColor, b: QColor, share: float) -> QColor:
    """`a` moved `share` of the way towards `b`: a light tint on a light background, a dark one on a dark."""
    return QColor(
        *(round(x + (y - x) * share) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3]))
    )


def _markdown_html(text: str) -> str:
    """The AI's Markdown as an HTML fragment (Qt's own Markdown reader), to sit inside a chat bubble."""
    doc = QTextDocument()
    doc.setMarkdown(text)
    body = re.search(r"<body[^>]*>(.*)</body>", doc.toHtml(), re.S)
    return body.group(1) if body else html.escape(text)


def _bubble(inner: str, colour: str, right: bool) -> str:
    """One chat message: a full-width row with the message in a coloured cell, pushed to the right (yours) or
    left (the AI's) by an empty cell."""
    cell = f'<td bgcolor="{colour}" style="padding: 8px">{inner}</td>'
    gap = '<td width="18%"></td>'
    return (
        f'<table width="100%" cellspacing="6" cellpadding="8"><tr>{gap + cell if right else cell + gap}'
        f"</tr></table>"
    )
