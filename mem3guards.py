"""
MEM 3 - Guards Registration + Email Entry + Dashboard Email Status
Edge-AI Based Smart Crowd Management System

Features:
  1. First page with 4 Guard Cards to collect Guard Name + Email for 4 Guards.
  2. Validates inputs and atomically saves guard details to guards.json.
  3. Transitions to / integrates with Mem 2's Live Dashboard (mem2dashboard.py).
  4. Displays overall and per-guard Email Sent Status on the Dashboard
     (supports both direct calls from Mem 4 and file-based polling).

Only the Python standard library is used (plus mem2dashboard in this repo).

HOW MAIN.PY / MEM 4 CAN USE THIS MODULE:
    from mem3guards import (
        run_guards_registration,
        launch_app,
        load_guards,
        get_guard_emails,
        attach_email_status_to_dashboard,
        update_email_status,
    )

    # Option A: Full GUI flow (4 Guard Cards first -> Live Dashboard)
    # launch_app(count_provider=my_count_fn, capacity_provider=my_cap_fn)

    # Option B: Collect guards first, then build Dashboard yourself
    # guards = run_guards_registration()
    # dash = Dashboard(root, count_provider=my_count_fn)
    # panel = attach_email_status_to_dashboard(dash)
    # ... when Mem 4 sends an alert email:
    # update_email_status(dash, sent=True, recipients=get_guard_emails(),
    #                     crowd_status=dash.status)
"""

import json
import os
import re
import time
import tkinter as tk
from datetime import datetime
from tkinter import messagebox

try:
    from mem2dashboard import Dashboard
except ImportError:  # pragma: no cover - allows standalone unit tests without mem2dashboard
    Dashboard = None


# ---------------------------------------------------------------- settings
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GUARDS_FILE = os.path.join(BASE_DIR, "guards.json")
EMAIL_STATUS_FILE = os.path.join(BASE_DIR, "email_status.json")
GUARD_COUNT = 4
STATUS_POLL_MS = 1000

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

COLORS = {
    "bg": "#f4f6f8",
    "card": "#ffffff",
    "border": "#dfe4ea",
    "text": "#2d3436",
    "muted": "#7f8c8d",
    "secondary": "#34495e",
    "primary": "#0984e3",
    "primary_dark": "#0767b2",
    "green": "#1e9e4a",
    "green_bg": "#eafaf1",
    "amber": "#c27c0e",
    "amber_bg": "#fef5e7",
    "red": "#d62828",
    "red_bg": "#fdecec",
    "slate_bg": "#eef2f5",
}


# ---------------------------------------------------------------- validation & IO
def _now_iso():
    return datetime.now().isoformat(timespec="seconds")


def _now_hms():
    return datetime.now().strftime("%H:%M:%S")


def is_valid_email(email):
    """Return True if email matches standard user@domain.tld format."""
    if not isinstance(email, str):
        return False
    return bool(EMAIL_REGEX.match(email.strip()))


def validate_guard(name, email, guard_number=1):
    """Validate a single guard's name and email. Returns (is_valid, error_message)."""
    clean_name = (name or "").strip()
    clean_email = (email or "").strip()
    if not clean_name:
        return False, f"Guard {guard_number}: Name is required."
    if not clean_email:
        return False, f"Guard {guard_number}: Email is required."
    if not is_valid_email(clean_email):
        return False, f"Guard {guard_number}: Enter a valid email address."
    return True, ""


def validate_all_guards(guards):
    """Validate all 4 guard entries. Returns (all_valid, list_of_errors)."""
    errors = []
    if len(guards) != GUARD_COUNT:
        errors.append(f"Exactly {GUARD_COUNT} guards are required (got {len(guards)}).")
        return False, errors

    for idx, guard in enumerate(guards, start=1):
        ok, err = validate_guard(guard.get("name", ""), guard.get("email", ""), idx)
        if not ok:
            errors.append(err)
    return len(errors) == 0, errors


def _atomic_write_json(path, payload):
    """Atomically write JSON to disk to avoid partial reads by other modules."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.{time.time_ns()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    os.replace(tmp_path, path)


def _read_json_safe(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _normalize_guard_record(raw, index):
    if not isinstance(raw, dict):
        raw = {}
    return {
        "id": int(raw.get("id", index)),
        "name": str(raw.get("name", "")).strip(),
        "email": str(raw.get("email", "")).strip(),
        "email_sent": bool(raw.get("email_sent", False)),
        "last_email_status": str(raw.get("last_email_status") or "Not sent yet"),
        "last_sent_at": raw.get("last_sent_at"),
    }


def load_guards(path=GUARDS_FILE):
    """Load saved guards from guards.json. Returns a list of guard dicts."""
    data = _read_json_safe(path)
    if data is None:
        return []
    raw_list = data.get("guards") if isinstance(data, dict) else data
    if not isinstance(raw_list, list):
        return []
    return [
        _normalize_guard_record(item, idx)
        for idx, item in enumerate(raw_list[:GUARD_COUNT], start=1)
    ]


def get_guard_emails(path=GUARDS_FILE):
    """Return a list of registered guard email addresses from guards.json."""
    return [g["email"] for g in load_guards(path) if g.get("email")]


def save_guards(guards, path=GUARDS_FILE, email_status=None):
    """Validate and save 4 guards to guards.json. Returns the saved payload."""
    ok, errors = validate_all_guards(guards)
    if not ok:
        raise ValueError(" ".join(errors))

    existing = _read_json_safe(path)
    existing_guards = {}
    if isinstance(existing, dict) and isinstance(existing.get("guards"), list):
        for idx, g in enumerate(existing["guards"], start=1):
            if isinstance(g, dict):
                existing_guards[int(g.get("id", idx))] = g

    normalized = []
    for idx, g in enumerate(guards, start=1):
        prev = existing_guards.get(idx, {})
        same_email = prev.get("email", "").strip().lower() == g["email"].strip().lower()
        normalized.append({
            "id": idx,
            "name": g["name"].strip(),
            "email": g["email"].strip(),
            "email_sent": bool(g.get("email_sent", prev.get("email_sent", False) if same_email else False)),
            "last_email_status": str(
                g.get(
                    "last_email_status",
                    prev.get("last_email_status", "Not sent yet") if same_email else "Not sent yet",
                )
            ),
            "last_sent_at": g.get("last_sent_at", prev.get("last_sent_at") if same_email else None),
        })

    if email_status is None and isinstance(existing, dict):
        email_status = existing.get("email_status")
    if not isinstance(email_status, dict):
        email_status = {
            "sent": False,
            "state": "NOT_SENT",
            "message": "4 guards registered - Email not sent yet",
            "recipients_count": len(normalized),
            "timestamp": None,
            "crowd_status": None,
        }

    payload = {
        "guards": normalized,
        "updated_at": _now_iso(),
        "email_status": email_status,
    }
    _atomic_write_json(path, payload)
    return payload


def load_email_status(status_path=EMAIL_STATUS_FILE, guards_path=GUARDS_FILE):
    """Load the latest email delivery status from email_status.json or guards.json."""
    data = _read_json_safe(status_path)
    if isinstance(data, dict) and "message" in data:
        return data

    guards_data = _read_json_safe(guards_path)
    if isinstance(guards_data, dict) and isinstance(guards_data.get("email_status"), dict):
        return guards_data["email_status"]

    guards = load_guards(guards_path)
    if guards:
        return {
            "sent": False,
            "state": "NOT_SENT",
            "message": f"{len(guards)} guards registered - Email not sent yet",
            "recipients_count": len(guards),
            "timestamp": None,
            "crowd_status": None,
            "per_guard": [],
        }

    return {
        "sent": False,
        "state": "NOT_SENT",
        "message": "Not sent yet",
        "recipients_count": 0,
        "timestamp": None,
        "crowd_status": None,
        "per_guard": [],
    }


def update_email_status(
    dashboard=None,
    *,
    sent=False,
    state=None,
    message="",
    recipients=None,
    crowd_status=None,
    timestamp=None,
    per_guard=None,
    status_path=EMAIL_STATUS_FILE,
    guards_path=GUARDS_FILE,
):
    """
    Persist email alert status and update Dashboard's Email Status display.

    Can be called directly by Mem 4 after sending (or skipping/failing) an alert email:
        update_email_status(dash, sent=True, recipients=emails, crowd_status="OVERCROWDED")
    """
    ts = timestamp or _now_hms()
    resolved_state = state or ("SENT" if sent else "FAILED")
    rec_list = list(recipients) if recipients is not None else get_guard_emails(guards_path)
    count = len(rec_list)

    if not message:
        if resolved_state == "SENT":
            suffix = f" ({crowd_status})" if crowd_status else ""
            message = f"Email sent to {count} guard(s) at {ts}{suffix}"
        elif resolved_state == "COOLDOWN":
            message = f"Alert active - cooldown (1 email / 5 min) at {ts}"
        elif resolved_state == "NOT_SENT":
            message = "Not sent yet"
        else:
            message = f"Email failed to send at {ts}"

    status_payload = {
        "sent": bool(sent),
        "state": resolved_state,
        "message": message,
        "recipients": rec_list,
        "recipients_count": count,
        "crowd_status": crowd_status,
        "timestamp": ts,
        "updated_at": _now_iso(),
        "per_guard": per_guard or [],
    }
    _atomic_write_json(status_path, status_payload)

    # Also update guards.json so per-guard email status stays synchronized
    guards_data = _read_json_safe(guards_path)
    if isinstance(guards_data, dict) and isinstance(guards_data.get("guards"), list):
        rec_set = {e.strip().lower() for e in rec_list}
        per_guard_map = {
            str(item.get("email", "")).strip().lower(): item
            for item in (per_guard or [])
            if isinstance(item, dict)
        }
        for idx, guard in enumerate(guards_data["guards"], start=1):
            if not isinstance(guard, dict):
                continue
            g_email = str(guard.get("email", "")).strip().lower()
            if not rec_set or g_email in rec_set:
                item = per_guard_map.get(g_email, {})
                g_sent = bool(item.get("sent", sent))
                if resolved_state == "COOLDOWN":
                    # Preserve previous sent flag during cooldown
                    guard["last_email_status"] = f"Cooldown ({ts})"
                elif g_sent:
                    guard["email_sent"] = True
                    guard["last_email_status"] = f"Sent at {ts}"
                    guard["last_sent_at"] = ts
                elif resolved_state == "NOT_SENT":
                    guard["email_sent"] = False
                    guard["last_email_status"] = "Not sent yet"
                else:
                    guard["email_sent"] = False
                    guard["last_email_status"] = item.get("error") or f"Failed at {ts}"
            guard["id"] = int(guard.get("id", idx))
        guards_data["email_status"] = status_payload
        guards_data["updated_at"] = _now_iso()
        _atomic_write_json(guards_path, guards_data)

    if dashboard is not None:
        _apply_status_to_dashboard(dashboard, status_payload)
        panel = getattr(dashboard, "_mem3_status_panel", None)
        if panel is not None:
            try:
                if panel.winfo_exists():
                    panel.refresh()
            except tk.TclError:
                pass

    return status_payload


def _truncate(text, max_len=24):
    text = str(text or "")
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _status_color(state):
    return {
        "SENT": COLORS["green"],
        "COOLDOWN": COLORS["amber"],
        "FAILED": COLORS["red"],
    }.get(state, COLORS["secondary"])


def _status_badge_colors(state):
    return {
        "SENT": (COLORS["green"], COLORS["green_bg"]),
        "COOLDOWN": (COLORS["amber"], COLORS["amber_bg"]),
        "FAILED": (COLORS["red"], COLORS["red_bg"]),
    }.get(state, (COLORS["secondary"], COLORS["slate_bg"]))


def _apply_status_to_dashboard(dashboard, status_payload):
    msg = status_payload.get("message") or "Not sent yet"
    state = status_payload.get("state", "NOT_SENT")
    try:
        dashboard.set_email_status(msg)
        if hasattr(dashboard, "email_lbl"):
            dashboard.email_lbl.config(fg=_status_color(state))
    except tk.TclError:
        pass


# ---------------------------------------------------------------- Page 1: 4 Guards Cards
class GuardsRegistrationFrame(tk.Frame):
    """First-page UI containing 4 Guard Cards for Name + Email collection."""

    def __init__(self, master, guards_path=GUARDS_FILE, on_continue=None,
                 continue_label="Save & Open Dashboard ->"):
        super().__init__(master, bg=COLORS["bg"])
        self.guards_path = guards_path
        self.on_continue = on_continue
        self.continue_label = continue_label
        self.card_vars = []
        self.card_status_labels = []
        self.saved_guards = None

        self._build()
        self._load_existing()

    def _build(self):
        header = tk.Frame(self, bg=COLORS["primary"], pady=14, padx=20)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Guards Registration & Alert Email Setup",
            font=("Arial", 20, "bold"),
            fg="white",
            bg=COLORS["primary"],
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Enter Name and Email for all 4 Security Guards to receive crowd alerts (saved to guards.json)",
            font=("Arial", 10),
            fg="#e8f4fd",
            bg=COLORS["primary"],
        ).pack(anchor="w", pady=(3, 0))

        grid = tk.Frame(self, bg=COLORS["bg"], padx=18, pady=16)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1, uniform="guard_col")
        grid.columnconfigure(1, weight=1, uniform="guard_col")

        for idx in range(GUARD_COUNT):
            row = idx // 2
            col = idx % 2
            self._build_guard_card(grid, idx + 1, row, col)

        self.feedback_lbl = tk.Label(
            self,
            text="Fill in all 4 guard cards to continue.",
            bg=COLORS["bg"],
            fg=COLORS["muted"],
            font=("Arial", 10),
        )
        self.feedback_lbl.pack(pady=(0, 8))

        btn_bar = tk.Frame(self, bg=COLORS["bg"], padx=18, pady=12)
        btn_bar.pack(fill="x")

        tk.Button(
            btn_bar,
            text="Clear All",
            command=self.clear_all,
            bg="#ffffff",
            fg=COLORS["text"],
            activebackground="#ecf0f1",
            relief="solid",
            bd=1,
            font=("Arial", 10),
            padx=14,
            pady=7,
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            btn_bar,
            text=self.continue_label,
            command=self._handle_save_and_continue,
            bg=COLORS["green"],
            fg="white",
            activebackground="#17823c",
            activeforeground="white",
            relief="flat",
            font=("Arial", 11, "bold"),
            padx=18,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

        tk.Button(
            btn_bar,
            text="Save Only",
            command=self._handle_save_only,
            bg=COLORS["primary"],
            fg="white",
            activebackground=COLORS["primary_dark"],
            activeforeground="white",
            relief="flat",
            font=("Arial", 10, "bold"),
            padx=14,
            pady=8,
            cursor="hand2",
        ).pack(side="right", padx=(0, 10))

    def _build_guard_card(self, parent, guard_num, row, col):
        card = tk.Frame(
            parent,
            bg=COLORS["card"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
            padx=16,
            pady=14,
        )
        card.grid(row=row, column=col, padx=8, pady=8, sticky="nsew")

        top_row = tk.Frame(card, bg=COLORS["card"])
        top_row.pack(fill="x", pady=(0, 8))

        badge = tk.Label(
            top_row,
            text=f"GUARD {guard_num}",
            bg="#e8f4fd",
            fg=COLORS["primary_dark"],
            font=("Arial", 9, "bold"),
            padx=8,
            pady=3,
        )
        badge.pack(side="left")

        status_lbl = tk.Label(
            top_row,
            text="Pending",
            bg=COLORS["card"],
            fg=COLORS["muted"],
            font=("Arial", 9),
        )
        status_lbl.pack(side="right")

        name_var = tk.StringVar()
        email_var = tk.StringVar()

        tk.Label(
            card,
            text="Guard Name",
            bg=COLORS["card"],
            fg=COLORS["secondary"],
            font=("Arial", 9, "bold"),
        ).pack(anchor="w")
        name_entry = tk.Entry(
            card,
            textvariable=name_var,
            font=("Arial", 11),
            bg="#fbfcfd",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
            width=28,
        )
        name_entry.pack(fill="x", pady=(3, 10), ipady=4)

        tk.Label(
            card,
            text="Email Address",
            bg=COLORS["card"],
            fg=COLORS["secondary"],
            font=("Arial", 9, "bold"),
        ).pack(anchor="w")
        email_entry = tk.Entry(
            card,
            textvariable=email_var,
            font=("Arial", 11),
            bg="#fbfcfd",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
            width=28,
        )
        email_entry.pack(fill="x", pady=(3, 2), ipady=4)

        idx = guard_num - 1
        name_var.trace_add("write", lambda *_args, i=idx: self._refresh_card_status(i))
        email_var.trace_add("write", lambda *_args, i=idx: self._refresh_card_status(i))

        self.card_vars.append((name_var, email_var))
        self.card_status_labels.append(status_lbl)

    def _load_existing(self):
        existing = load_guards(self.guards_path)
        for idx, guard in enumerate(existing[:GUARD_COUNT]):
            name_var, email_var = self.card_vars[idx]
            name_var.set(guard.get("name", ""))
            email_var.set(guard.get("email", ""))
        if len(existing) == GUARD_COUNT:
            self.feedback_lbl.config(
                text=f"Loaded {GUARD_COUNT} guards from {os.path.basename(self.guards_path)}.",
                fg=COLORS["primary_dark"],
            )

    def _refresh_card_status(self, idx):
        name_var, email_var = self.card_vars[idx]
        name = name_var.get().strip()
        email = email_var.get().strip()
        lbl = self.card_status_labels[idx]
        if not name and not email:
            lbl.config(text="Pending", fg=COLORS["muted"])
            return
        ok, _ = validate_guard(name, email, idx + 1)
        if ok:
            lbl.config(text="Ready", fg=COLORS["green"])
        elif email and not is_valid_email(email):
            lbl.config(text="Invalid email", fg=COLORS["red"])
        else:
            lbl.config(text="Incomplete", fg=COLORS["amber"])

    def collect_entries(self):
        return [
            {"id": idx + 1, "name": n.get().strip(), "email": e.get().strip()}
            for idx, (n, e) in enumerate(self.card_vars)
        ]

    def clear_all(self):
        for name_var, email_var in self.card_vars:
            name_var.set("")
            email_var.set("")
        self.feedback_lbl.config(text="Cleared all fields.", fg=COLORS["muted"])

    def _save(self):
        entries = self.collect_entries()
        ok, errors = validate_all_guards(entries)
        if not ok:
            for idx, (n, e) in enumerate(self.card_vars):
                valid, _ = validate_guard(n.get(), e.get(), idx + 1)
                self.card_status_labels[idx].config(
                    text="Ready" if valid else "Required",
                    fg=COLORS["green"] if valid else COLORS["red"],
                )
            self.feedback_lbl.config(text=errors[0], fg=COLORS["red"])
            messagebox.showerror("Validation Error", "\n".join(errors), parent=self)
            return None

        payload = save_guards(entries, path=self.guards_path)
        self.saved_guards = payload["guards"]
        self.feedback_lbl.config(
            text=f"Saved {GUARD_COUNT} guards to {os.path.basename(self.guards_path)}.",
            fg=COLORS["green"],
        )
        return self.saved_guards

    def _handle_save_only(self):
        guards = self._save()
        if guards is not None:
            messagebox.showinfo(
                "Guards Saved",
                f"Successfully saved {len(guards)} guards to {os.path.basename(self.guards_path)}.",
                parent=self,
            )

    def _handle_save_and_continue(self):
        guards = self._save()
        if guards is not None and self.on_continue is not None:
            self.on_continue(guards)


# ---------------------------------------------------------------- Page 2 Extension: Email Status Panel
class GuardEmailStatusPanel(tk.Frame):
    """
    Dashboard extension showing overall Email Sent Status and all 4 Guard Cards'
    delivery status, plus an 'Edit Guards' button and live polling.
    """

    def __init__(
        self,
        dashboard,
        guards_path=GUARDS_FILE,
        status_path=EMAIL_STATUS_FILE,
        poll_ms=STATUS_POLL_MS,
    ):
        super().__init__(dashboard.root, bg=COLORS["bg"], padx=10, pady=4)
        self.dashboard = dashboard
        self.guards_path = guards_path
        self.status_path = status_path
        self.poll_ms = poll_ms
        self._guard_widgets = []

        self._build()
        self.pack(fill="x", pady=(0, 10))
        self._poll()

    def _build(self):
        header = tk.Frame(self, bg=COLORS["bg"])
        header.pack(fill="x", pady=(0, 6))

        tk.Label(
            header,
            text="Registered Guards & Email Alert Status",
            bg=COLORS["bg"],
            fg=COLORS["text"],
            font=("Arial", 10, "bold"),
        ).pack(side="left")

        self.overall_badge = tk.Label(
            header,
            text="NOT SENT",
            bg=COLORS["slate_bg"],
            fg=COLORS["secondary"],
            font=("Arial", 9, "bold"),
            padx=8,
            pady=2,
        )
        self.overall_badge.pack(side="left", padx=10)

        tk.Button(
            header,
            text="Edit Guards",
            command=self.open_edit_modal,
            bg="#ffffff",
            fg=COLORS["primary_dark"],
            activebackground="#ecf0f1",
            relief="solid",
            bd=1,
            font=("Arial", 9, "bold"),
            padx=10,
            pady=2,
            cursor="hand2",
        ).pack(side="right")

        cards_row = tk.Frame(self, bg=COLORS["bg"])
        cards_row.pack(fill="x")
        for idx in range(GUARD_COUNT):
            cards_row.columnconfigure(idx, weight=1, uniform="dash_guard_col")
            box = tk.Frame(
                cards_row,
                bg=COLORS["card"],
                highlightbackground=COLORS["border"],
                highlightthickness=1,
                padx=8,
                pady=6,
            )
            box.grid(row=0, column=idx, padx=4, sticky="nsew")

            name_lbl = tk.Label(
                box,
                text=f"Guard {idx + 1}: Not registered",
                bg=COLORS["card"],
                fg=COLORS["text"],
                font=("Arial", 9, "bold"),
                anchor="w",
            )
            name_lbl.pack(fill="x")

            email_lbl = tk.Label(
                box,
                text="-",
                bg=COLORS["card"],
                fg=COLORS["muted"],
                font=("Arial", 8),
                anchor="w",
            )
            email_lbl.pack(fill="x")

            sent_lbl = tk.Label(
                box,
                text="Not sent yet",
                bg=COLORS["slate_bg"],
                fg=COLORS["secondary"],
                font=("Arial", 8, "bold"),
                padx=5,
                pady=2,
                anchor="w",
            )
            sent_lbl.pack(fill="x", pady=(4, 0))

            self._guard_widgets.append((name_lbl, email_lbl, sent_lbl))

    def refresh(self):
        status = load_email_status(self.status_path, self.guards_path)
        _apply_status_to_dashboard(self.dashboard, status)

        state = status.get("state", "NOT_SENT")
        badge_text = {
            "SENT": "EMAIL SENT",
            "COOLDOWN": "COOLDOWN (5 MIN)",
            "FAILED": "SEND FAILED",
        }.get(state, "NOT SENT")
        fg, bg = _status_badge_colors(state)
        self.overall_badge.config(text=badge_text, fg=fg, bg=bg)

        guards = load_guards(self.guards_path)
        for idx in range(GUARD_COUNT):
            name_lbl, email_lbl, sent_lbl = self._guard_widgets[idx]
            if idx < len(guards):
                g = guards[idx]
                name_lbl.config(text=_truncate(f"G{idx + 1}: {g['name']}", 22))
                email_lbl.config(text=_truncate(g["email"], 24))
                g_status = g.get("last_email_status", "Not sent yet")
                if g.get("email_sent"):
                    s_fg, s_bg = COLORS["green"], COLORS["green_bg"]
                elif "failed" in g_status.lower():
                    s_fg, s_bg = COLORS["red"], COLORS["red_bg"]
                elif "cooldown" in g_status.lower():
                    s_fg, s_bg = COLORS["amber"], COLORS["amber_bg"]
                else:
                    s_fg, s_bg = COLORS["secondary"], COLORS["slate_bg"]
                sent_lbl.config(text=_truncate(g_status, 24), fg=s_fg, bg=s_bg)
            else:
                name_lbl.config(text=f"Guard {idx + 1}: Not registered")
                email_lbl.config(text="-")
                sent_lbl.config(
                    text="Not registered",
                    fg=COLORS["muted"],
                    bg=COLORS["slate_bg"],
                )

    def _poll(self):
        if not self.winfo_exists():
            return
        self.refresh()
        self.after(self.poll_ms, self._poll)

    def open_edit_modal(self):
        win = tk.Toplevel(self.dashboard.root)
        win.title("Edit Registered Guards")
        win.configure(bg=COLORS["bg"])
        win.resizable(False, False)
        win.transient(self.dashboard.root)
        win.grab_set()

        def on_saved(_guards):
            self.refresh()
            win.destroy()

        frame = GuardsRegistrationFrame(
            win,
            guards_path=self.guards_path,
            on_continue=on_saved,
            continue_label="Save & Return to Dashboard",
        )
        frame.pack(fill="both", expand=True)


def attach_email_status_to_dashboard(
    dashboard,
    guards_path=GUARDS_FILE,
    status_path=EMAIL_STATUS_FILE,
    poll_ms=STATUS_POLL_MS,
):
    """Attach Mem 3's Guard & Email Sent Status panel onto an existing Mem 2 Dashboard."""
    panel = getattr(dashboard, "_mem3_status_panel", None)
    if panel is not None and panel.winfo_exists():
        panel.refresh()
        return panel
    panel = GuardEmailStatusPanel(
        dashboard,
        guards_path=guards_path,
        status_path=status_path,
        poll_ms=poll_ms,
    )
    dashboard._mem3_status_panel = panel
    return panel


# ---------------------------------------------------------------- entrypoints
def run_guards_registration(guards_path=GUARDS_FILE):
    """
    Open the first-page 4 Guards Registration window.
    Returns the saved list of 4 guard dicts, or None if the user closes without continuing.
    """
    result = {"guards": None}
    root = tk.Tk()
    root.title("Smart Crowd Management - Guards Registration (Step 1)")
    root.configure(bg=COLORS["bg"])
    root.resizable(False, False)

    def on_complete(guards):
        result["guards"] = guards
        root.destroy()

    frame = GuardsRegistrationFrame(
        root,
        guards_path=guards_path,
        on_continue=on_complete,
    )
    frame.pack(fill="both", expand=True)
    root.mainloop()
    return result["guards"]


def launch_app(
    count_provider=None,
    capacity_provider=None,
    guards_path=GUARDS_FILE,
    status_path=EMAIL_STATUS_FILE,
):
    """
    Complete Mem 3 -> Mem 2 GUI flow:
      1. Show the 4 Guards Registration cards on the first page.
      2. Save guards.json.
      3. Open the Live Dashboard displaying Email Sent Status.
    """
    if Dashboard is None:
        raise ImportError("mem2dashboard.py must be available alongside mem3guards.py.")

    guards = run_guards_registration(guards_path=guards_path)
    if not guards:
        return None

    root = tk.Tk()
    dash = Dashboard(
        root,
        count_provider=count_provider,
        capacity_provider=capacity_provider,
    )
    attach_email_status_to_dashboard(
        dash,
        guards_path=guards_path,
        status_path=status_path,
    )
    root.mainloop()
    return dash


def main():
    launch_app()


if __name__ == "__main__":
    main()
