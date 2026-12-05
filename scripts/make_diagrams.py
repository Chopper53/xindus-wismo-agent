"""Draws the README diagrams as SVG (docs/diagrams/*.svg). Run: python scripts/make_diagrams.py

One colour per kind of work, the same in every view:
  blue   plain code (decides)      purple  AI (words the answer)     orange  a person
  teal   partners and services     slate   data and config           green   sent automatically
"""

from __future__ import annotations

from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "diagrams"
FONT = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "'SF Mono', Menlo, Consolas, monospace"

KIND = {  # stroke, fill, text
    "code": ("#2563EB", "#EFF6FF", "#1E3A8A"),
    "ai": ("#7C3AED", "#F5F3FF", "#4C1D95"),
    "person": ("#EA580C", "#FFF7ED", "#7C2D12"),
    "partner": ("#0D9488", "#F0FDFA", "#134E4A"),
    "data": ("#64748B", "#F8FAFC", "#1E293B"),
    "auto": ("#16A34A", "#F0FDF4", "#14532D"),
    "customer": ("#DB2777", "#FDF2F8", "#831843"),
}
INK, MUTED = "#0F172A", "#475569"


class Svg:
    def __init__(self, w: int, h: int, title: str, subtitle: str = ""):
        self.w, self.h, self.parts = w, h, []
        self.parts.append(f'<rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="22" fill="#FFFFFF" '
                          f'stroke="#E2E8F0" stroke-width="2"/>')
        self.text(40, 52, title, 26, INK, 800)
        if subtitle:
            self.text(40, 80, subtitle, 15, MUTED)

    def text(self, x, y, s, size=14, color=INK, weight=400, anchor="start", font=FONT, italic=False):
        style = ' font-style="italic"' if italic else ""
        self.parts.append(f'<text x="{x}" y="{y}" font-family="{font}" font-size="{size}" font-weight="{weight}" '
                          f'fill="{color}" text-anchor="{anchor}"{style}>{escape(s)}</text>')

    def card(self, x, y, w, h, kind, title, lines=(), badge=None, title_size=17, line_size=13.5, center=False):
        stroke, fill, ink = KIND[kind]
        self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{fill}" stroke="{stroke}" '
                          f'stroke-width="2"/>')
        self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="7" rx="3.5" fill="{stroke}"/>')
        tx = x + w / 2 if center else x + (54 if badge is not None else 18)
        anchor = "middle" if center else "start"
        if badge is not None:
            self.circle(x + 30, y + 34, 14, stroke, str(badge))
        self.text(tx, y + 40, title, title_size, ink, 700, anchor)
        for i, line in enumerate(lines):
            self.text(tx if center else x + 18, y + 66 + i * (line_size + 7), line, line_size, MUTED, 400, anchor)

    def circle(self, cx, cy, r, color, label="", size=14):
        self.parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{color}"/>')
        if label:
            self.text(cx, cy + size * 0.36, label, size, "#FFFFFF", 800, "middle")

    def pill(self, x, y, s, kind, size=12.5, w=None):
        stroke, fill, ink = KIND[kind]
        w = w or int(len(s) * size * 0.58 + 26)
        self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{size + 14}" rx="{(size + 14) / 2}" '
                          f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        self.text(x + w / 2, y + size + 3.5, s, size, ink, 600, "middle")
        return w

    def arrow(self, points, color="#94A3B8", label="", dashed=False, label_at=0.5, width=2.5, label_dy=-8):
        d = "M " + " L ".join(f"{px} {py}" for px, py in points)
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        mid = color.lstrip("#")
        self.parts.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{dash} '
                          f'stroke-linejoin="round" marker-end="url(#a{mid})"/>')
        if label:
            (x1, y1), (x2, y2) = points[0], points[-1]
            if len(points) > 2:
                (x1, y1), (x2, y2) = points[len(points) // 2 - 1], points[len(points) // 2]
            lx, ly = x1 + (x2 - x1) * label_at, y1 + (y2 - y1) * label_at
            w = len(label) * 6.6 + 16
            self.parts.append(f'<rect x="{lx - w / 2}" y="{ly + label_dy - 14}" width="{w}" height="21" rx="10.5" '
                              f'fill="#FFFFFF" stroke="{color}" stroke-width="1"/>')
            self.text(lx, ly + label_dy + 1, label, 12, color, 600, "middle")

    def save(self, name):
        colors = sorted({v[0] for v in KIND.values()} | {"#94A3B8", "#DC2626", "#475569"})
        markers = "".join(
            f'<marker id="a{c.lstrip("#")}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="{c}"/></marker>' for c in colors)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
               f'viewBox="0 0 {self.w} {self.h}"><defs>{markers}</defs>' + "".join(self.parts) + "</svg>")
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{name}.svg").write_text(svg)


def legend(s: Svg, x, y, items=("code", "ai", "person", "partner", "data", "auto")):
    names = {"code": "plain code decides", "ai": "AI words it", "person": "a person",
             "partner": "partners & services", "data": "data & config", "auto": "sent automatically",
             "customer": "customer"}
    for k in items:
        stroke, fill, _ = KIND[k]
        s.parts.append(f'<rect x="{x}" y="{y - 12}" width="16" height="16" rx="5" fill="{fill}" stroke="{stroke}" '
                       f'stroke-width="2"/>')
        s.text(x + 24, y + 1, names[k], 13, MUTED, 500)
        x += 24 + len(names[k]) * 7.2 + 26


# ---- 1. at a glance ------------------------------------------------------------------------------------
def at_a_glance():
    s = Svg(1240, 600, "At a glance", "A customer asks where their parcel is. Code finds the truth, AI words it, "
            "code checks it, and only critical cases reach a person.")
    # customer
    s.card(40, 150, 230, 150, "customer", "Customer", ["asks on chat", "", ""], center=True)
    s.pill(62, 222, "“Where is XD-10011?", "customer", 13, 186)
    s.pill(62, 258, "it’s been 10 days”", "customer", 13, 186)
    # agent
    s.parts.append('<rect x="330" y="112" width="500" height="300" rx="20" fill="#FFFFFF" stroke="#CBD5E1" '
                   'stroke-width="2" stroke-dasharray="6 6"/>')
    s.text(580, 140, "THE AGENT  ·  a few seconds per message", 13, MUTED, 700, "middle")
    s.card(355, 156, 450, 70, "code", "Understand the message", ["router: question, small talk, complaint?"],
           badge=1, line_size=12.5)
    s.card(355, 238, 450, 70, "code", "Find the facts", ["asks every partner, builds one timeline, no AI"],
           badge=2, line_size=12.5)
    s.card(355, 320, 450, 76, "ai", "Write, then check every claim", ["AI drafts 3 replies · code checks each one"],
           badge=3, line_size=12.5)
    s.arrow([(270, 225), (328, 225)], "#DB2777")
    # partners
    s.text(345, 452, "PARTNERS ASKED", 12, MUTED, 700)
    for i, (name, sub) in enumerate([("Xindus", "pickup · India"), ("Airline", "flight"),
                                     ("US customs", "broker"), ("FedEx", "last mile")]):
        x = 345 + i * 122
        s.card(x, 465, 112, 74, "partner", name, [sub], center=True, title_size=14.5, line_size=12)
    s.arrow([(580, 412), (580, 462)], "#0D9488", dashed=True)
    # outcomes
    s.card(890, 112, 310, 128, "auto", "Answered in seconds",
           ["routine questions, every claim", "checked against the timeline", "e.g. “where is it?”"])
    s.card(890, 262, 310, 150, "person", "A support person replies",
           ["critical: damage, refund, anger,", "sarcasm, unclear data, 3rd ask", "draft ready in the inbox",
            "44 / 44 critical caught in tests"])
    s.card(890, 434, 310, 105, "partner", "Parcel chased",
           ["partner message sent automatically,", "or a task for a person to act"])
    s.arrow([(830, 225), (860, 225), (860, 176), (888, 176)], "#16A34A")
    s.arrow([(830, 260), (860, 260), (860, 337), (888, 337)], "#EA580C")
    s.arrow([(830, 300), (850, 300), (850, 486), (888, 486)], "#0D9488")
    legend(s, 40, 578, ("code", "ai", "person", "partner", "auto", "customer"))
    s.save("1-at-a-glance")


# ---- 2. architecture -----------------------------------------------------------------------------------
def architecture():
    s = Svg(1240, 760, "Technical architecture", "Python 3.12, standard-library HTTP server, SQLite. Every external "
            "service is optional and switches itself off without a key.")
    # channels
    s.text(40, 126, "CHANNELS", 12, MUTED, 700)
    for i, (t, sub) in enumerate([("Customer chat", "/   WhatsApp-style"), ("Support inbox", "/ops   plain words"),
                                  ("Technical view", "/ops/tech   every step")]):
        s.card(40 + i * 250, 138, 230, 82, "customer" if i == 0 else "person", t, [sub], title_size=16)
    s.card(800, 138, 400, 82, "code", "web.py  ·  JSON API", ["POST /api/chat · /api/cases/{id}/approve",
                                                             ], title_size=16, line_size=12.5)
    s.arrow([(770, 179), (798, 179)], "#2563EB")
    # desk + store
    s.card(40, 262, 560, 96, "code", "Desk  ·  desk.py",
           ["batches quick messages · one case per shipment · repeat contacts", "case, partner-message and parcel-task states"],
           title_size=16, line_size=12.5)
    s.card(640, 262, 260, 96, "data", "SQLite store", ["store.py · history survives", "a restart"], title_size=16,
           line_size=12.5)
    s.card(940, 262, 260, 96, "data", "config/rules.yaml",
           ["expected hours per step,", "routing policy, sensitive words"], title_size=16, line_size=12.5)
    s.arrow([(1000, 220), (1000, 240), (320, 240), (320, 260)], "#2563EB")
    s.arrow([(600, 310), (638, 310)], "#64748B")
    # pipeline
    s.parts.append('<rect x="40" y="398" width="1160" height="210" rx="18" fill="#F8FAFC" stroke="#CBD5E1" '
                   'stroke-width="2"/>')
    s.text(60, 426, "PIPELINE  ·  pipeline.py  ·  one method per step", 12, MUTED, 700)
    stages = [("code", "Router", ["router.py", "4 typed questions", "Pydantic-validated"], "0"),
              ("code", "Case file", ["diagnosis.py · no AI", "timeline, status,", "facts F1.. unknowns U1.."], "1"),
              ("ai", "Writer", ["template, or the LLM", "agent: 3 drafts", "citing F/U ids"], "2"),
              ("code", "Guard", ["checks.py", "13 checks,", "send back once"], "3"),
              ("code", "Routing", ["routing.py", "reply: auto / person", "parcel: none/auto/person"], "4")]
    for i, (k, t, lines, b) in enumerate(stages):
        x = 60 + i * 228
        s.card(x, 440, 200, 150, k, t, lines, badge=b, title_size=16, line_size=12.5)
        if i < 4:
            s.arrow([(x + 200, 515), (x + 226, 515)], "#475569")
    s.arrow([(320, 358), (320, 396)], "#2563EB", "each message")
    # external services
    s.text(844, 703, "OUTSIDE SERVICES", 12, MUTED, 700, "middle")
    ext = [("Jev via OpenRouter", "typed intent · 8 s timeout", 160),
           ("4 partner APIs", "Xindus · airline · broker · FedEx", 388),
           ("Gemini (or Claude)", "75 s · 3 retries · 5.5 min cap", 616),
           ("Langfuse", "one trace per message", 1072)]
    for t, sub, cx in ext:
        s.card(cx - 110, 662, 220, 72, "partner", t, [sub], center=True, title_size=14.5, line_size=12)
    for cx, sx in ((160, 160), (388, 388), (616, 616)):
        s.arrow([(sx, 590), (cx, 660)], "#0D9488", dashed=True)
    s.arrow([(1140, 608), (1140, 660)], "#0D9488", "traces", dashed=True, label_dy=-2)
    s.arrow([(1040, 358), (1040, 376), (480, 376), (480, 438)], "#64748B", dashed=True)
    s.arrow([(1100, 358), (1100, 376), (1070, 376), (1070, 438)], "#64748B", dashed=True)
    s.text(760, 372, "rules", 12, "#64748B", 600, "middle")
    legend(s, 760, 126, ("code", "ai", "partner", "data"))
    s.save("2-architecture")


# ---- 3. one message, step by step -----------------------------------------------------------------------
def journey():
    s = Svg(1240, 690, "One message, step by step", "Cheap paths first. The AI runs only when code can't "
            "answer, and its answer is checked before anyone sees it.")
    y = 150
    s.card(40, y, 190, 110, "customer", "Message in", ["+ earlier chat turns", "“xd 10006” tidied"], title_size=16,
           line_size=12.5)
    s.card(280, y, 200, 110, "code", "Router", ["Jev: what is this?", "~0.5 s · no LLM"], badge=0, title_size=16,
           line_size=12.5)
    s.card(530, y, 200, 110, "code", "Case file", ["4 partners, 1 timeline", "rules decide the truth"], badge=1,
           title_size=16, line_size=12.5)
    s.card(780, y, 200, 110, "ai", "Writer", ["AI agent, 1 call", "3 drafts with citations"], badge=2,
           title_size=16, line_size=12.5)
    s.card(1030, y, 170, 110, "code", "Guard", ["13 checks", "on every claim"], badge=3, title_size=16,
           line_size=12.5)
    for x1, x2 in ((230, 278), (480, 528), (730, 778), (980, 1028)):
        s.arrow([(x1, y + 55), (x2, y + 55)], "#475569")
    # shortcuts
    s.card(280, 330, 200, 120, "auto", "Fixed reply", ["small talk, joke,", "nonsense: no AI, done"], title_size=15.5,
           line_size=12.5)
    s.arrow([(380, 260), (380, 328)], "#16A34A", "“hi”, “tell me a joke”", label_dy=8)
    s.card(530, 330, 200, 120, "code", "Template", ["wrong number, or a plain", "“where is it?”: no AI"],
           title_size=15.5, line_size=12.5)
    s.arrow([(630, 260), (630, 328)], "#2563EB", "simple & safe", label_dy=8)
    s.arrow([(730, 382), (1115, 382), (1115, 262)], "#2563EB")
    # send back
    s.arrow([(1060, 150), (1060, 124), (880, 124), (880, 148)], "#DC2626", "problems found: fix once", label_dy=2)
    # routing
    s.card(40, 330, 200, 120, "person", "Flagged for a person", ["abuse, change request,", "complaint: full path",
                                                                     "runs, then a person"],
           title_size=15.5, line_size=12.5)
    s.arrow([(300, 260), (300, 296), (140, 296), (140, 328)], "#EA580C")
    s.card(780, 470, 420, 140, "code", "Routing  ·  two separate decisions",
           ["Reply: sent automatically, unless critical", "Parcel: no task · chase partner automatically ·",
            "           or a task for a person"], badge=4, title_size=16, line_size=13)
    s.arrow([(1160, 260), (1160, 468)], "#475569", "checked", label_dy=8)
    s.card(410, 470, 330, 140, "person", "Critical: a person writes it", ["customer told “a teammate will reply”",
                                                                          "draft + reason waiting in /ops",
                                                                          "e.g. refund, damage, sarcasm"],
           title_size=16, line_size=12.5)
    s.card(40, 470, 330, 140, "auto", "Customer gets the reply", ["in seconds, every claim backed by an event",
                                                                  "e.g. “cleared US customs on 3 Dec;",
                                                                  "FedEx hasn’t scanned it yet”"],
           title_size=16, line_size=12.5)
    s.arrow([(778, 540), (742, 540)], "#EA580C", "critical", label_dy=-22)
    s.arrow([(900, 610), (900, 650), (205, 650), (205, 612)], "#16A34A", "routine: sent automatically", label_dy=4)
    s.save("3-message-journey")


# ---- 4. who replies, who acts ---------------------------------------------------------------------------
def decisions():
    s = Svg(1240, 680, "Who replies, and who acts on the parcel", "Plain code over config/rules.yaml. Any one "
            "signal is enough; the AI can only make routing stricter, never looser.")
    s.card(40, 120, 560, 500, "data", "The customer reply", [], title_size=19)
    triggers = ["a sensitive word: refund, damaged, lawyer, “paisa wapas”",
                "Jev: abuse, change request, or a problem (≥ 0.5)",
                "the AI asks for a person",
                "a hard check still fails after one fix",
                "an unknown partner code",
                "3rd question about the same parcel in a chat",
                "this chat already has an open case (sticky)"]
    for i, t in enumerate(triggers):
        yy = 180 + i * 44
        s.circle(78, yy, 12, "#EA580C", "!", 13)
        s.text(102, yy + 5, t, 14, INK)
    s.card(60, 500, 250, 100, "person", "A person writes it", ["ESCALATE · draft waiting"], title_size=15.5,
           line_size=12.5)
    s.card(330, 500, 250, 100, "auto", "Sent automatically", ["AUTO_SEND · none of these"], title_size=15.5,
           line_size=12.5)
    s.text(320, 488, "any one?   yes ←      → no", 13, MUTED, 700, "middle")
    s.text(320, 654, "AI failed, template stood in → HUMAN_REVIEW: a person glances first", 12.5, MUTED, 500,
           "middle", italic=True)

    s.card(640, 120, 560, 500, "data", "The parcel", [], title_size=19)
    s.text(668, 182, "Someone must act (task for a person):", 14.5, "#7C2D12", 700)
    for i, f in enumerate(["CUSTOMS_HOLD", "CONFLICT", "HANDOVER_UNCONFIRMED", "SEVERELY_OVERDUE",
                           "UNKNOWN_EVENT", "PARTNER_UNAVAILABLE"]):
        s.pill(668 + (i % 2) * 260, 198 + (i // 2) * 38, f, "person", 12.5, 240)
    s.text(668, 340, "A partner needs a nudge (routine):", 14.5, "#134E4A", 700)
    s.text(668, 364, "message sent automatically, task closes when they answer", 13.5, MUTED)
    s.text(668, 410, "Nothing wrong: no task.", 14.5, "#14532D", 700)
    s.card(660, 500, 520, 100, "partner", "Example: XD-10011", ["reply auto-sent (a factual answer), and a person",
                                                                "is asked to call FedEx about the missing scan"],
           title_size=15.5, line_size=12.5)
    s.text(620, 380, "decided", 12, MUTED, 600, "middle")
    s.text(620, 396, "separately", 12, MUTED, 600, "middle")
    s.save("4-who-replies-who-acts")


# ---- 5. quality loop ------------------------------------------------------------------------------------
def quality():
    s = Svg(1240, 560, "How quality is kept", "A plain script grades every reply (no AI judge), CI blocks "
            "regressions, and every live answer can be traced and audited.")
    cards = [
        (40, 130, "code", "Eval sets", ["main 34 · blind 12 · chats 7", "re-worded variants",
                                        "critical 44 + 12 look-alikes"], "1"),
        (340, 130, "code", "Script grades 6 questions", ["diagnosis · grounded · honest", "expected answer · drafts",
                                                          "handling (who replies)"], "2"),
        (640, 130, "code", "CI on every push", ["ruff · mypy · 138 tests", "offline evals + flip report",
                                                 "fails on any escape"], "3"),
        (940, 130, "partner", "Live traces", ["Langfuse: every LLM call", "in and out, prompt version",
                                              "technical view per case"], "4"),
        (940, 360, "person", "People audit", ["support edits drafts", "sample of auto-sent replies",
                                              "misses found"], "5"),
        (340, 360, "data", "Fix and grow", ["new eval case per miss", "rules.yaml / prompt change",
                                            "versioned, re-run"], "6"),
    ]
    for x, y, k, t, lines, b in cards:
        s.card(x, y, 260, 140, k, t, lines, badge=b, title_size=15.5, line_size=12.5)
    s.arrow([(300, 200), (338, 200)], "#475569")
    s.arrow([(600, 200), (638, 200)], "#475569")
    s.arrow([(900, 200), (938, 200)], "#475569", "ship", label_dy=-16)
    s.arrow([(1070, 270), (1070, 358)], "#475569")
    s.arrow([(938, 430), (602, 430)], "#475569", "every miss becomes a test")
    s.arrow([(470, 360), (470, 272)], "#475569", "re-run", label_dy=4)
    s.card(40, 360, 260, 140, "auto", "Two numbers never move", ["escapes (critical sent", "automatically) = 0",
                                                                  "critical recall = all"], title_size=15.5,
           line_size=12.5)
    s.text(620, 530, "every rate is printed with its 95% range: 44 / 44 still allows a true miss rate up to 8%", 13,
           MUTED, 500, "middle", italic=True)
    s.save("5-quality-loop")


if __name__ == "__main__":
    at_a_glance()
    architecture()
    journey()
    decisions()
    quality()
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.svg"))))
