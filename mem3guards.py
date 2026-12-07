"""
MEM 3 - Gate-wise Guards Registration + Email Entry + Video Launch + Dashboard Email Status
Edge-AI Based Smart Crowd Management System

Flow:
  Step 1: Ask how many gates there are.
  Step 2: Ask how many guards are assigned to each gate.
  Step 3: Show Guard Cards grouped by Gate (Gate 1 guards, Gate 2 guards, ...)
          to collect Guard Name + Email ID and save to guards.json.
  Step 4: Select a Video / Image input (or Demo Simulation mode), start crowd
          monitoring (phase1_crowd_monitor.py), and open Mem 2's Live Dashboard
          displaying both Crowd Status and Email Status.

Only the Python standard library is used (plus mem2dashboard / phase1_crowd_monitor
when available in this repository).
"""

import json
import logging
import os
import re
import smtplib
import ssl
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from email.message import EmailMessage
from tkinter import filedialog, messagebox

logger = logging.getLogger("mem3guards")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter("[%(levelname)s] %(asctime)s %(name)s: %(message)s", "%H:%M:%S")
    )
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)

try:
    from mem2dashboard import Dashboard, get_status
except ImportError:  # pragma: no cover - allows standalone unit tests without mem2dashboard
    Dashboard = None
    get_status = None


# ---------------------------------------------------------------- settings
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GUARDS_FILE = os.path.join(BASE_DIR, "guards.json")
EMAIL_STATUS_FILE = os.path.join(BASE_DIR, "email_status.json")
MONITOR_STATUS_FILE = os.path.join(BASE_DIR, "monitor_status.json")
LIVE_COUNT_FILE = os.path.join(BASE_DIR, "live_count.txt")
SMTP_CONFIG_FILE = os.path.join(BASE_DIR, "smtp_config.json")
PHASE1_SCRIPT = os.path.join(BASE_DIR, "phase1_crowd_monitor.py")
MAX_GATES = 20
MAX_GUARDS_PER_GATE = 20
STATUS_POLL_MS = 1000
ALERT_COOLDOWN_SECONDS = 300
SUPPORTED_MEDIA_EXTENSIONS = {
    ".mp4", ".avi", ".mov", ".mkv", ".wmv",
    ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff",
}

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


def _truncate(text, max_len=24):
    text = str(text or "")
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def validate_media_file(path):
    """Validate that a selected video or image file exists and has a supported extension."""
    clean = (path or "").strip().strip('"')
    if not clean:
        return False, "Please select a video or image file."
    if not os.path.isfile(clean):
        return False, f"File not found: {clean}"
    ext = os.path.splitext(clean)[1].lower()
    if ext not in SUPPORTED_MEDIA_EXTENSIONS:
        return False, f"Unsupported file type '{ext or '(none)'}'. Choose a video or image file."
    if os.path.getsize(clean) == 0:
        return False, f"Selected file is empty: {clean}"
    return True, ""


def load_monitor_status(path=MONITOR_STATUS_FILE):
    """Load the latest MEM 1 video monitoring status from monitor_status.json."""
    data = _read_json_safe(path)
    if isinstance(data, dict) and "state" in data:
        return data
    return {"state": "IDLE", "message": "Idle"}


def is_valid_email(email):
    """Return True if email matches standard user@domain.tld format."""
    if not isinstance(email, str):
        return False
    return bool(EMAIL_REGEX.match(email.strip()))


def validate_guard(name, email, label="Guard 1"):
    """Validate a single guard's name and email. Returns (is_valid, error_message)."""
    clean_name = (name or "").strip()
    clean_email = (email or "").strip()
    if not clean_name:
        return False, f"{label}: Name is required."
    if not clean_email:
        return False, f"{label}: Email is required."
    if not is_valid_email(clean_email):
        return False, f"{label}: Enter a valid email address."
    return True, ""


def validate_all_guards(guards):
    """Validate a flat list of guard entries. Returns (all_valid, list_of_errors)."""
    errors = []
    if not guards:
        return False, ["At least 1 gate and 1 guard are required."]

    for idx, guard in enumerate(guards, start=1):
        gate_label = guard.get("gate_name") or (
            f"Gate {guard['gate_id']}" if guard.get("gate_id") else None
        )
        pos = guard.get("guard_number_in_gate") or idx
        label = f"{gate_label} - Guard {pos}" if gate_label else f"Guard {idx}"
        ok, err = validate_guard(guard.get("name", ""), guard.get("email", ""), label)
        if not ok:
            errors.append(err)
    return len(errors) == 0, errors


def validate_gates(gates):
    """Validate gate-grouped guard entries. Returns (all_valid, list_of_errors)."""
    errors = []
    if not isinstance(gates, list) or not gates:
        return False, ["At least 1 gate is required."]

    for g_idx, gate in enumerate(gates, start=1):
        gate_name = str(gate.get("gate_name") or f"Gate {g_idx}").strip()
        gate_guards = gate.get("guards")
        if not isinstance(gate_guards, list) or not gate_guards:
            errors.append(f"{gate_name}: At least 1 guard is required.")
            continue
        for pos, guard in enumerate(gate_guards, start=1):
            label = f"{gate_name} - Guard {pos}"
            ok, err = validate_guard(
                guard.get("name", ""), guard.get("email", ""), label
            )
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


def _normalize_guard_record(raw, index, gate_id=1, gate_name="Gate 1", pos_in_gate=None):
    if not isinstance(raw, dict):
        raw = {}
    resolved_gate_id = int(raw.get("gate_id") or gate_id)
    resolved_gate_name = str(raw.get("gate_name") or gate_name or f"Gate {resolved_gate_id}").strip()
    resolved_pos = int(raw.get("guard_number_in_gate") or pos_in_gate or index)
    return {
        "id": int(raw.get("id", index)),
        "gate_id": resolved_gate_id,
        "gate_name": resolved_gate_name,
        "guard_number_in_gate": resolved_pos,
        "name": str(raw.get("name", "")).strip(),
        "email": str(raw.get("email", "")).strip(),
        "email_sent": bool(raw.get("email_sent", False)),
        "last_email_status": str(raw.get("last_email_status") or "Not sent yet"),
        "last_sent_at": raw.get("last_sent_at"),
    }


def _group_flat_guards_into_gates(guards):
    """Build a gate-grouped structure from a flat list of guard dicts."""
    gates_map = {}
    order = []
    for idx, raw in enumerate(guards, start=1):
        gate_id = int(raw.get("gate_id") or 1)
        gate_name = str(raw.get("gate_name") or f"Gate {gate_id}").strip()
        if gate_id not in gates_map:
            gates_map[gate_id] = {
                "gate_id": gate_id,
                "gate_name": gate_name,
                "guards": [],
            }
            order.append(gate_id)
        pos_in_gate = len(gates_map[gate_id]["guards"]) + 1
        gates_map[gate_id]["guards"].append(
            _normalize_guard_record(
                raw,
                index=idx,
                gate_id=gate_id,
                gate_name=gate_name,
                pos_in_gate=pos_in_gate,
            )
        )
    result = []
    for gate_id in order:
        entry = gates_map[gate_id]
        entry["guard_count"] = len(entry["guards"])
        result.append(entry)
    return result


def load_gates(path=GUARDS_FILE):
    """Load saved gates and their guards from guards.json."""
    data = _read_json_safe(path)
    if data is None:
        return []

    if isinstance(data, dict) and isinstance(data.get("gates"), list) and data["gates"]:
        gates = []
        running_id = 1
        for g_idx, raw_gate in enumerate(data["gates"], start=1):
            if not isinstance(raw_gate, dict):
                continue
            gate_id = int(raw_gate.get("gate_id", g_idx))
            gate_name = str(raw_gate.get("gate_name") or f"Gate {gate_id}").strip()
            raw_guards = raw_gate.get("guards") if isinstance(raw_gate.get("guards"), list) else []
            norm_guards = []
            for pos, rg in enumerate(raw_guards, start=1):
                norm_guards.append(
                    _normalize_guard_record(
                        rg,
                        index=running_id,
                        gate_id=gate_id,
                        gate_name=gate_name,
                        pos_in_gate=pos,
                    )
                )
                running_id += 1
            gates.append({
                "gate_id": gate_id,
                "gate_name": gate_name,
                "guard_count": len(norm_guards),
                "guards": norm_guards,
            })
        return gates

    flat = load_guards(path)
    return _group_flat_guards_into_gates(flat) if flat else []


def load_guards(path=GUARDS_FILE):
    """Load saved guards as a flat list of guard dicts from guards.json."""
    data = _read_json_safe(path)
    if data is None:
        return []

    if isinstance(data, dict) and isinstance(data.get("guards"), list) and data["guards"]:
        return [
            _normalize_guard_record(item, idx)
            for idx, item in enumerate(data["guards"], start=1)
        ]

    if isinstance(data, dict) and isinstance(data.get("gates"), list):
        flat = []
        running_id = 1
        for g_idx, gate in enumerate(data["gates"], start=1):
            if not isinstance(gate, dict):
                continue
            gate_id = int(gate.get("gate_id", g_idx))
            gate_name = str(gate.get("gate_name") or f"Gate {gate_id}").strip()
            for pos, rg in enumerate(gate.get("guards", []), start=1):
                flat.append(
                    _normalize_guard_record(
                        rg,
                        index=running_id,
                        gate_id=gate_id,
                        gate_name=gate_name,
                        pos_in_gate=pos,
                    )
                )
                running_id += 1
        return flat

    if isinstance(data, list):
        return [_normalize_guard_record(item, idx) for idx, item in enumerate(data, start=1)]

    return []


def get_guard_emails(path=GUARDS_FILE):
    """Return a list of unique-ordered registered guard email addresses from guards.json."""
    return list(dict.fromkeys(
        g["email"].strip() for g in load_guards(path) if g.get("email", "").strip()
    ))


def load_smtp_config(path=SMTP_CONFIG_FILE):
    """Load SMTP settings; keep passwords in the SMTP_PASSWORD environment variable."""
    data = _read_json_safe(path)
    if not isinstance(data, dict):
        data = {}
    try:
        port = int(data.get("port") or os.getenv("SMTP_PORT", "587"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid SMTP port in {path}.") from exc
    return {
        "host": str(data.get("host") or os.getenv("SMTP_HOST", "")).strip(),
        "port": port,
        "sender": str(data.get("sender") or os.getenv("SMTP_SENDER", "")).strip(),
        "username": str(data.get("username") or os.getenv("SMTP_USERNAME", "")).strip(),
        "use_tls": bool(data.get("use_tls", True)),
        "password": str(os.getenv("SMTP_PASSWORD", "")).strip(),
    }


def save_smtp_config(config, path=SMTP_CONFIG_FILE):
    """Persist SMTP connection settings without storing the account password."""
    try:
        port = int(config.get("port", 587))
    except (TypeError, ValueError) as exc:
        raise ValueError("SMTP port must be a number.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("SMTP port must be between 1 and 65535.")

    clean = {
        "host": str(config.get("host", "")).strip(),
        "port": port,
        "sender": str(config.get("sender", "")).strip(),
        "username": str(config.get("username", "")).strip(),
        "use_tls": bool(config.get("use_tls", True)),
    }
    _atomic_write_json(path, clean)
    password = str(config.get("password", "")).strip()
    if password:
        os.environ["SMTP_PASSWORD"] = password
    return clean


def send_guard_alert_email(
    recipients,
    crowd_status,
    count,
    max_capacity,
    occupancy,
    config=None,
):
    """Send an alert email to the registered guards using the configured SMTP server."""
    recipients = list(dict.fromkeys(
        str(address).strip() for address in recipients if str(address).strip()
    ))
    if not recipients:
        raise ValueError("No registered guard email addresses.")

    smtp = load_smtp_config() if config is None else dict(config)
    missing = [key for key in ("host", "sender", "password") if not smtp.get(key)]
    if missing:
        raise ValueError("SMTP settings are incomplete: " + ", ".join(missing))

    email = EmailMessage()
    email["From"] = smtp["sender"]
    email["To"] = ", ".join(recipients)
    email["Subject"] = f"URGENT: Crowd alert - {crowd_status}"
    email.set_content(
        "Automatic crowd management alert\n\n"
        f"Total Count: {count}\n"
        f"Max Capacity: {max_capacity}\n"
        f"Occupancy %: {occupancy:.1f}%\n"
        f"Status: {crowd_status}\n"
        "Action: Stop Entry\n"
        "Please stop new entry and check the monitored area immediately."
    )

    with smtplib.SMTP(smtp["host"], smtp["port"], timeout=20) as server:
        if smtp.get("use_tls", True):
            server.starttls(context=ssl.create_default_context())
        server.login(smtp.get("username") or smtp["sender"], smtp["password"])
        server.send_message(email, from_addr=smtp["sender"], to_addrs=recipients)
    return recipients


def save_gates(gates, path=GUARDS_FILE, email_status=None):
    """
    Validate and atomically save gate-grouped guards to guards.json.
    Stores both structured 'gates' and flat 'guards' for full module compatibility.
    """
    ok, errors = validate_gates(gates)
    if not ok:
        raise ValueError(" ".join(errors))

    existing_by_email = {}
    for prev in load_guards(path):
        if prev.get("email"):
            existing_by_email[prev["email"].strip().lower()] = prev

    normalized_gates = []
    flat_guards = []
    global_id = 1

    for g_idx, raw_gate in enumerate(gates, start=1):
        gate_id = int(raw_gate.get("gate_id", g_idx))
        gate_name = str(raw_gate.get("gate_name") or f"Gate {gate_id}").strip()
        gate_guards = []
        for pos, g in enumerate(raw_gate.get("guards", []), start=1):
            clean_email = str(g["email"]).strip()
            prev = existing_by_email.get(clean_email.lower(), {})
            record = {
                "id": global_id,
                "gate_id": gate_id,
                "gate_name": gate_name,
                "guard_number_in_gate": pos,
                "name": str(g["name"]).strip(),
                "email": clean_email,
                "email_sent": bool(g.get("email_sent", prev.get("email_sent", False))),
                "last_email_status": str(
                    g.get("last_email_status", prev.get("last_email_status", "Not sent yet"))
                ),
                "last_sent_at": g.get("last_sent_at", prev.get("last_sent_at")),
            }
            gate_guards.append(record)
            flat_guards.append(dict(record))
            global_id += 1

        normalized_gates.append({
            "gate_id": gate_id,
            "gate_name": gate_name,
            "guard_count": len(gate_guards),
            "guards": gate_guards,
        })

    existing_raw = _read_json_safe(path)
    if email_status is None and isinstance(existing_raw, dict):
        email_status = existing_raw.get("email_status")
    if not isinstance(email_status, dict):
        email_status = {
            "sent": False,
            "state": "NOT_SENT",
            "message": (
                f"{len(normalized_gates)} gate(s), {len(flat_guards)} guard(s) registered "
                "- Email not sent yet"
            ),
            "recipients_count": len(flat_guards),
            "timestamp": None,
            "crowd_status": None,
        }

    payload = {
        "total_gates": len(normalized_gates),
        "total_guards": len(flat_guards),
        "gates": normalized_gates,
        "guards": flat_guards,
        "updated_at": _now_iso(),
        "email_status": email_status,
    }
    _atomic_write_json(path, payload)
    return payload


def save_guards(guards, path=GUARDS_FILE, email_status=None):
    """Save a flat list of guard dicts by grouping them into gates."""
    ok, errors = validate_all_guards(guards)
    if not ok:
        raise ValueError(" ".join(errors))
    return save_gates(_group_flat_guards_into_gates(guards), path=path, email_status=email_status)


def load_email_status(status_path=EMAIL_STATUS_FILE, guards_path=GUARDS_FILE):
    """Load the latest email delivery status from email_status.json or guards.json."""
    data = _read_json_safe(status_path)
    if isinstance(data, dict) and "message" in data:
        return data

    guards_data = _read_json_safe(guards_path)
    if isinstance(guards_data, dict) and isinstance(guards_data.get("email_status"), dict):
        return guards_data["email_status"]

    gates = load_gates(guards_path)
    guards = load_guards(guards_path)
    if guards:
        return {
            "sent": False,
            "state": "NOT_SENT",
            "message": f"{len(gates)} gate(s), {len(guards)} guard(s) registered - Email not sent yet",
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


def _apply_status_to_guard_list(guard_list, rec_set, per_guard_map, sent, resolved_state, ts):
    for idx, guard in enumerate(guard_list, start=1):
        if not isinstance(guard, dict):
            continue
        g_email = str(guard.get("email", "")).strip().lower()
        if not rec_set or g_email in rec_set:
            item = per_guard_map.get(g_email, {})
            g_sent = bool(item.get("sent", sent))
            if resolved_state == "COOLDOWN":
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

    guards_data = _read_json_safe(guards_path)
    if isinstance(guards_data, dict):
        rec_set = {e.strip().lower() for e in rec_list}
        per_guard_map = {
            str(item.get("email", "")).strip().lower(): item
            for item in (per_guard or [])
            if isinstance(item, dict)
        }
        if isinstance(guards_data.get("guards"), list):
            _apply_status_to_guard_list(
                guards_data["guards"], rec_set, per_guard_map, sent, resolved_state, ts
            )
        if isinstance(guards_data.get("gates"), list):
            for gate in guards_data["gates"]:
                if isinstance(gate, dict) and isinstance(gate.get("guards"), list):
                    _apply_status_to_guard_list(
                        gate["guards"], rec_set, per_guard_map, sent, resolved_state, ts
                    )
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


# ---------------------------------------------------------------- Scrollable helper
def _make_scrollable_frame(parent, height=340, bg=COLORS["bg"]):
    """Create a vertically scrollable container frame inside parent."""
    wrapper = tk.Frame(parent, bg=bg)
    canvas = tk.Canvas(wrapper, bg=bg, highlightthickness=0, height=height)
    scrollbar = tk.Scrollbar(wrapper, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, bg=bg)

    inner.bind(
        "<Configure>",
        lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
    )
    win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
    canvas.bind(
        "<Configure>",
        lambda e: canvas.itemconfigure(win_id, width=e.width),
    )
    canvas.configure(yscrollcommand=scrollbar.set)

    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    def _on_mousewheel(event):
        if canvas.winfo_exists():
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    canvas.bind("<Enter>", lambda _e: canvas.bind_all("<MouseWheel>", _on_mousewheel))
    canvas.bind("<Leave>", lambda _e: canvas.unbind_all("<MouseWheel>"))
    canvas.bind("<Destroy>", lambda _e: canvas.unbind_all("<MouseWheel>"))

    return wrapper, inner


# ---------------------------------------------------------------- Step-by-step Wizard
class GuardsWizardFrame(tk.Frame):
    """
    Multi-step registration UI:
      Step 1: Number of Gates
      Step 2: Number of Guards for each Gate
      Step 3: Guard Cards grouped by Gate (Gate 1 -> Gate 2 -> ...)
      Step 4 (optional): Select Video/Image input (or Demo Simulation) & Launch
    """

    def __init__(
        self,
        master,
        guards_path=GUARDS_FILE,
        include_video_step=True,
        on_complete=None,
    ):
        super().__init__(master, bg=COLORS["bg"])
        self.guards_path = guards_path
        self.include_video_step = include_video_step
        self.on_complete = on_complete

        self.num_gates = 2
        self.guards_per_gate = [2, 2]
        self.saved_payload = None
        self.selected_video_path = ""
        self.source_mode = "video"  # "video" | "simulation"

        # Cache entered guard values across step navigation
        self._draft_values = {}  # (gate_idx, guard_pos) -> (name, email)
        self._load_existing_into_state()

        self.header = tk.Frame(self, bg=COLORS["primary"], pady=14, padx=20)
        self.header.pack(fill="x")
        self.title_lbl = tk.Label(
            self.header,
            text="Smart Crowd Management - Gates & Guards Setup",
            font=("Arial", 18, "bold"),
            fg="white",
            bg=COLORS["primary"],
        )
        self.title_lbl.pack(anchor="w")
        self.subtitle_lbl = tk.Label(
            self.header,
            text="",
            font=("Arial", 10),
            fg="#e8f4fd",
            bg=COLORS["primary"],
        )
        self.subtitle_lbl.pack(anchor="w", pady=(3, 0))

        self.body = tk.Frame(self, bg=COLORS["bg"], padx=18, pady=14)
        self.body.pack(fill="both", expand=True)

        self._show_step1_gates()

    def _load_existing_into_state(self):
        gates = load_gates(self.guards_path)
        if not gates:
            return
        self.num_gates = len(gates)
        self.guards_per_gate = [max(1, len(g["guards"])) for g in gates]
        for g_idx, gate in enumerate(gates):
            for pos, guard in enumerate(gate["guards"]):
                self._draft_values[(g_idx, pos)] = (
                    guard.get("name", ""),
                    guard.get("email", ""),
                )

    def _clear_body(self):
        for w in self.body.winfo_children():
            w.destroy()

    # ------------------------------------------------------------ Step 1: Number of Gates
    def _show_step1_gates(self):
        self._clear_body()
        total_steps = 4 if self.include_video_step else 3
        self.subtitle_lbl.config(
            text=f"Step 1 of {total_steps}: Enter how many gates are in the venue"
        )

        card = tk.Frame(
            self.body,
            bg=COLORS["card"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
            padx=28,
            pady=24,
        )
        card.pack(fill="both", expand=True, pady=10)

        tk.Label(
            card,
            text="How many gates are there?",
            bg=COLORS["card"],
            fg=COLORS["text"],
            font=("Arial", 15, "bold"),
        ).pack(anchor="w")
        tk.Label(
            card,
            text="Choose the total number of entry/exit gates (1 to 20). Next, you will set how many guards are at each gate.",
            bg=COLORS["card"],
            fg=COLORS["muted"],
            font=("Arial", 10),
            wraplength=560,
            justify="left",
        ).pack(anchor="w", pady=(4, 18))

        gate_var = tk.StringVar(value=str(self.num_gates))

        row = tk.Frame(card, bg=COLORS["card"])
        row.pack(anchor="w", pady=(0, 14))
        tk.Label(
            row,
            text="Number of Gates:",
            bg=COLORS["card"],
            fg=COLORS["secondary"],
            font=("Arial", 11, "bold"),
        ).pack(side="left", padx=(0, 10))

        spin = tk.Spinbox(
            row,
            from_=1,
            to=MAX_GATES,
            textvariable=gate_var,
            width=6,
            font=("Arial", 14, "bold"),
            justify="center",
            relief="solid",
            bd=1,
        )
        spin.pack(side="left")

        quick = tk.Frame(card, bg=COLORS["card"])
        quick.pack(anchor="w", pady=(0, 10))
        tk.Label(
            quick,
            text="Quick select:",
            bg=COLORS["card"],
            fg=COLORS["muted"],
            font=("Arial", 9),
        ).pack(side="left", padx=(0, 8))
        for n in (1, 2, 3, 4, 5, 6):
            tk.Button(
                quick,
                text=f"{n} Gate{'s' if n > 1 else ''}",
                command=lambda val=n: gate_var.set(str(val)),
                bg=COLORS["slate_bg"],
                fg=COLORS["text"],
                relief="flat",
                font=("Arial", 9, "bold"),
                padx=8,
                pady=4,
                cursor="hand2",
            ).pack(side="left", padx=3)

        err_lbl = tk.Label(
            card, text="", bg=COLORS["card"], fg=COLORS["red"], font=("Arial", 10)
        )
        err_lbl.pack(anchor="w", pady=(8, 0))

        def go_next():
            try:
                val = int(gate_var.get().strip())
            except ValueError:
                err_lbl.config(text="Please enter a valid whole number for gates.")
                return
            if not (1 <= val <= MAX_GATES):
                err_lbl.config(text=f"Number of gates must be between 1 and {MAX_GATES}.")
                return
            self.num_gates = val
            while len(self.guards_per_gate) < val:
                self.guards_per_gate.append(2)
            self.guards_per_gate = self.guards_per_gate[:val]
            self._show_step2_counts()

        footer = tk.Frame(self.body, bg=COLORS["bg"])
        footer.pack(fill="x", pady=(12, 0))
        tk.Button(
            footer,
            text="Next: Guards per Gate ->",
            command=go_next,
            bg=COLORS["primary"],
            fg="white",
            activebackground=COLORS["primary_dark"],
            activeforeground="white",
            relief="flat",
            font=("Arial", 11, "bold"),
            padx=18,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

    # ------------------------------------------------------------ Step 2: Guards per Gate
    def _show_step2_counts(self):
        self._clear_body()
        total_steps = 4 if self.include_video_step else 3
        self.subtitle_lbl.config(
            text=f"Step 2 of {total_steps}: Specify how many guards are assigned to each gate"
        )

        tk.Label(
            self.body,
            text=f"How many guards for each of the {self.num_gates} gate(s)?",
            bg=COLORS["bg"],
            fg=COLORS["text"],
            font=("Arial", 13, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        scroll_wrap, inner = _make_scrollable_frame(self.body, height=250, bg=COLORS["bg"])
        scroll_wrap.pack(fill="both", expand=True)

        count_vars = []
        total_lbl = tk.Label(
            self.body,
            text="",
            bg=COLORS["bg"],
            fg=COLORS["primary_dark"],
            font=("Arial", 10, "bold"),
        )

        def update_total(*_args):
            total = 0
            for v in count_vars:
                try:
                    n = int(v.get().strip())
                    if n > 0:
                        total += n
                except ValueError:
                    pass
            total_lbl.config(
                text=f"Total Guards across {self.num_gates} gate(s): {total}"
            )

        for g_idx in range(self.num_gates):
            row_card = tk.Frame(
                inner,
                bg=COLORS["card"],
                highlightbackground=COLORS["border"],
                highlightthickness=1,
                padx=16,
                pady=10,
            )
            row_card.pack(fill="x", pady=4, padx=2)

            badge = tk.Label(
                row_card,
                text=f"GATE {g_idx + 1}",
                bg="#e8f4fd",
                fg=COLORS["primary_dark"],
                font=("Arial", 10, "bold"),
                padx=10,
                pady=3,
            )
            badge.pack(side="left")

            tk.Label(
                row_card,
                text=f"Number of guards at Gate {g_idx + 1}:",
                bg=COLORS["card"],
                fg=COLORS["text"],
                font=("Arial", 10),
            ).pack(side="left", padx=12)

            var = tk.StringVar(value=str(self.guards_per_gate[g_idx]))
            var.trace_add("write", update_total)
            count_vars.append(var)

            tk.Spinbox(
                row_card,
                from_=1,
                to=MAX_GUARDS_PER_GATE,
                textvariable=var,
                width=5,
                font=("Arial", 12, "bold"),
                justify="center",
                relief="solid",
                bd=1,
            ).pack(side="right")

        total_lbl.pack(anchor="w", pady=(8, 0))
        update_total()

        err_lbl = tk.Label(
            self.body, text="", bg=COLORS["bg"], fg=COLORS["red"], font=("Arial", 10)
        )
        err_lbl.pack(anchor="w", pady=(4, 0))

        def go_next():
            parsed = []
            for idx, v in enumerate(count_vars, start=1):
                try:
                    val = int(v.get().strip())
                except ValueError:
                    err_lbl.config(text=f"Gate {idx}: Enter a valid whole number.")
                    return
                if not (1 <= val <= MAX_GUARDS_PER_GATE):
                    err_lbl.config(
                        text=f"Gate {idx}: Guards must be between 1 and {MAX_GUARDS_PER_GATE}."
                    )
                    return
                parsed.append(val)
            self.guards_per_gate = parsed
            self._show_step3_cards()

        footer = tk.Frame(self.body, bg=COLORS["bg"])
        footer.pack(fill="x", pady=(10, 0))
        tk.Button(
            footer,
            text="<- Back",
            command=self._show_step1_gates,
            bg="#ffffff",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
            font=("Arial", 10),
            padx=14,
            pady=7,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            footer,
            text="Next: Enter Guard Details ->",
            command=go_next,
            bg=COLORS["primary"],
            fg="white",
            activebackground=COLORS["primary_dark"],
            activeforeground="white",
            relief="flat",
            font=("Arial", 11, "bold"),
            padx=18,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

    # ------------------------------------------------------------ Step 3: Gate-by-Gate Guard Cards
    def _show_step3_cards(self):
        self._clear_body()
        total_steps = 4 if self.include_video_step else 3
        total_guards = sum(self.guards_per_gate)
        self.subtitle_lbl.config(
            text=f"Step 3 of {total_steps}: Enter Name and Email for each Gate's guards ({total_guards} total)"
        )

        scroll_wrap, inner = _make_scrollable_frame(self.body, height=340, bg=COLORS["bg"])
        scroll_wrap.pack(fill="both", expand=True)

        # Store entries per gate: list of (gate_idx, pos, name_var, email_var, status_lbl)
        card_refs = []

        def sync_draft(g_idx, pos, name_var, email_var):
            self._draft_values[(g_idx, pos)] = (name_var.get(), email_var.get())

        for g_idx, g_count in enumerate(self.guards_per_gate):
            gate_section = tk.Frame(inner, bg=COLORS["bg"])
            gate_section.pack(fill="x", pady=(4, 10))

            gate_hdr = tk.Frame(gate_section, bg="#e8f4fd", padx=12, pady=6)
            gate_hdr.pack(fill="x", pady=(0, 6))
            tk.Label(
                gate_hdr,
                text=f"GATE {g_idx + 1}  ({g_count} Guard{'s' if g_count > 1 else ''})",
                bg="#e8f4fd",
                fg=COLORS["primary_dark"],
                font=("Arial", 10, "bold"),
            ).pack(side="left")

            grid = tk.Frame(gate_section, bg=COLORS["bg"])
            grid.pack(fill="x")
            grid.columnconfigure(0, weight=1, uniform=f"gate_{g_idx}_col")
            grid.columnconfigure(1, weight=1, uniform=f"gate_{g_idx}_col")

            for pos in range(g_count):
                row = pos // 2
                col = pos % 2
                card = tk.Frame(
                    grid,
                    bg=COLORS["card"],
                    highlightbackground=COLORS["border"],
                    highlightthickness=1,
                    padx=14,
                    pady=10,
                )
                card.grid(row=row, column=col, padx=5, pady=5, sticky="nsew")

                top_row = tk.Frame(card, bg=COLORS["card"])
                top_row.pack(fill="x", pady=(0, 6))
                tk.Label(
                    top_row,
                    text=f"GATE {g_idx + 1} - GUARD {pos + 1}",
                    bg=COLORS["slate_bg"],
                    fg=COLORS["secondary"],
                    font=("Arial", 8, "bold"),
                    padx=6,
                    pady=2,
                ).pack(side="left")

                status_lbl = tk.Label(
                    top_row,
                    text="Pending",
                    bg=COLORS["card"],
                    fg=COLORS["muted"],
                    font=("Arial", 8, "bold"),
                )
                status_lbl.pack(side="right")

                saved_name, saved_email = self._draft_values.get((g_idx, pos), ("", ""))
                name_var = tk.StringVar(value=saved_name)
                email_var = tk.StringVar(value=saved_email)

                tk.Label(
                    card,
                    text="Guard Name",
                    bg=COLORS["card"],
                    fg=COLORS["secondary"],
                    font=("Arial", 9, "bold"),
                ).pack(anchor="w")
                tk.Entry(
                    card,
                    textvariable=name_var,
                    font=("Arial", 10),
                    bg="#fbfcfd",
                    fg=COLORS["text"],
                    relief="solid",
                    bd=1,
                    width=26,
                ).pack(fill="x", pady=(2, 7), ipady=3)

                tk.Label(
                    card,
                    text="Email Address",
                    bg=COLORS["card"],
                    fg=COLORS["secondary"],
                    font=("Arial", 9, "bold"),
                ).pack(anchor="w")
                tk.Entry(
                    card,
                    textvariable=email_var,
                    font=("Arial", 10),
                    bg="#fbfcfd",
                    fg=COLORS["text"],
                    relief="solid",
                    bd=1,
                    width=26,
                ).pack(fill="x", pady=(2, 2), ipady=3)

                def refresh_card(_g=g_idx, _p=pos, _nv=name_var, _ev=email_var, _sl=status_lbl):
                    sync_draft(_g, _p, _nv, _ev)
                    n = _nv.get().strip()
                    em = _ev.get().strip()
                    if not n and not em:
                        _sl.config(text="Pending", fg=COLORS["muted"])
                        return
                    ok, _ = validate_guard(n, em, f"Gate {_g + 1} - Guard {_p + 1}")
                    if ok:
                        _sl.config(text="Ready", fg=COLORS["green"])
                    elif em and not is_valid_email(em):
                        _sl.config(text="Invalid email", fg=COLORS["red"])
                    else:
                        _sl.config(text="Incomplete", fg=COLORS["amber"])

                name_var.trace_add("write", lambda *_a, fn=refresh_card: fn())
                email_var.trace_add("write", lambda *_a, fn=refresh_card: fn())
                refresh_card()

                card_refs.append((g_idx, pos, name_var, email_var, status_lbl))

        feedback_lbl = tk.Label(
            self.body,
            text=f"Saved details will be stored in {os.path.basename(self.guards_path)}.",
            bg=COLORS["bg"],
            fg=COLORS["muted"],
            font=("Arial", 9),
        )
        feedback_lbl.pack(pady=(6, 4))

        def collect_gates_payload():
            gates_out = [
                {
                    "gate_id": g_idx + 1,
                    "gate_name": f"Gate {g_idx + 1}",
                    "guards": [],
                }
                for g_idx in range(self.num_gates)
            ]
            for g_idx, pos, nv, ev, _sl in card_refs:
                gates_out[g_idx]["guards"].append({
                    "guard_number_in_gate": pos + 1,
                    "name": nv.get().strip(),
                    "email": ev.get().strip(),
                })
            return gates_out

        def save_all(show_popup=False):
            gates_out = collect_gates_payload()
            ok, errors = validate_gates(gates_out)
            if not ok:
                for g_idx, pos, nv, ev, sl in card_refs:
                    valid, _ = validate_guard(
                        nv.get(), ev.get(), f"Gate {g_idx + 1} - Guard {pos + 1}"
                    )
                    sl.config(
                        text="Ready" if valid else "Required",
                        fg=COLORS["green"] if valid else COLORS["red"],
                    )
                feedback_lbl.config(text=errors[0], fg=COLORS["red"])
                messagebox.showerror("Validation Error", "\n".join(errors), parent=self)
                return None

            payload = save_gates(gates_out, path=self.guards_path)
            self.saved_payload = payload
            feedback_lbl.config(
                text=(
                    f"Saved {payload['total_gates']} gate(s) & "
                    f"{payload['total_guards']} guard(s) to {os.path.basename(self.guards_path)}."
                ),
                fg=COLORS["green"],
            )
            if show_popup:
                messagebox.showinfo(
                    "Guards Saved",
                    f"Saved {payload['total_gates']} gate(s) and {payload['total_guards']} guard(s) to {os.path.basename(self.guards_path)}.",
                    parent=self,
                )
            return payload

        def clear_all():
            for _g, _p, nv, ev, _sl in card_refs:
                nv.set("")
                ev.set("")
            feedback_lbl.config(text="Cleared all guard fields.", fg=COLORS["muted"])

        def save_and_next():
            payload = save_all(show_popup=False)
            if payload is None:
                return
            if self.include_video_step:
                self._show_step4_video()
            elif self.on_complete is not None:
                self.on_complete(
                    {
                        "guards": payload["guards"],
                        "gates": payload["gates"],
                        "video_path": self.selected_video_path,
                        "mode": self.source_mode,
                    }
                )

        footer = tk.Frame(self.body, bg=COLORS["bg"])
        footer.pack(fill="x", pady=(6, 0))

        tk.Button(
            footer,
            text="<- Back",
            command=self._show_step2_counts,
            bg="#ffffff",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
            font=("Arial", 10),
            padx=12,
            pady=7,
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            footer,
            text="Clear All",
            command=clear_all,
            bg="#ffffff",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
            font=("Arial", 10),
            padx=12,
            pady=7,
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))

        next_text = (
            "Save & Next: Video Input ->"
            if self.include_video_step
            else "Save & Return to Dashboard"
        )
        tk.Button(
            footer,
            text=next_text,
            command=save_and_next,
            bg=COLORS["green"],
            fg="white",
            activebackground="#17823c",
            activeforeground="white",
            relief="flat",
            font=("Arial", 10, "bold"),
            padx=16,
            pady=8,
            cursor="hand2",
        ).pack(side="right")

        tk.Button(
            footer,
            text="Save Only",
            command=lambda: save_all(show_popup=True),
            bg=COLORS["primary"],
            fg="white",
            activebackground=COLORS["primary_dark"],
            activeforeground="white",
            relief="flat",
            font=("Arial", 10, "bold"),
            padx=14,
            pady=8,
            cursor="hand2",
        ).pack(side="right", padx=(0, 8))

    # ------------------------------------------------------------ Step 4: Video Input
    def _show_step4_video(self):
        self._clear_body()
        self.subtitle_lbl.config(
            text="Step 4 of 4: Select Video / Image Input and open the Live Dashboard"
        )

        gates = load_gates(self.guards_path)
        total_guards = sum(len(g["guards"]) for g in gates)

        summary = tk.Frame(
            self.body,
            bg=COLORS["green_bg"],
            highlightbackground=COLORS["green"],
            highlightthickness=1,
            padx=14,
            pady=8,
        )
        summary.pack(fill="x", pady=(0, 12))
        tk.Label(
            summary,
            text=(
                f"Saved {len(gates)} gate(s) and {total_guards} guard(s) to "
                f"{os.path.basename(self.guards_path)}."
            ),
            bg=COLORS["green_bg"],
            fg=COLORS["green"],
            font=("Arial", 10, "bold"),
        ).pack(anchor="w")

        card = tk.Frame(
            self.body,
            bg=COLORS["card"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
            padx=22,
            pady=18,
        )
        card.pack(fill="both", expand=True)

        tk.Label(
            card,
            text="Crowd Monitoring Input Source",
            bg=COLORS["card"],
            fg=COLORS["text"],
            font=("Arial", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            card,
            text="Select the room video or image to monitor. The Dashboard will show live Crowd Status and Guard Email Status.",
            bg=COLORS["card"],
            fg=COLORS["muted"],
            font=("Arial", 10),
            wraplength=580,
            justify="left",
        ).pack(anchor="w", pady=(3, 14))

        mode_var = tk.StringVar(value=self.source_mode)
        path_var = tk.StringVar(value=self.selected_video_path)

        tk.Radiobutton(
            card,
            text="Monitor a Video or Image file (runs phase1_crowd_monitor.py + Live Dashboard)",
            variable=mode_var,
            value="video",
            bg=COLORS["card"],
            fg=COLORS["text"],
            font=("Arial", 10, "bold"),
            activebackground=COLORS["card"],
        ).pack(anchor="w")

        picker_row = tk.Frame(card, bg=COLORS["card"], padx=22, pady=8)
        picker_row.pack(fill="x")
        path_entry = tk.Entry(
            picker_row,
            textvariable=path_var,
            font=("Arial", 10),
            bg="#fbfcfd",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
        )
        path_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))

        def browse_file():
            chosen = filedialog.askopenfilename(
                parent=self,
                title="Select a video or image for crowd monitoring",
                filetypes=[
                    (
                        "Videos and images",
                        "*.mp4 *.avi *.mov *.mkv *.wmv *.jpg *.jpeg *.png *.bmp *.tif *.tiff",
                    ),
                    ("Video files", "*.mp4 *.avi *.mov *.mkv *.wmv"),
                    ("Image files", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff"),
                    ("All files", "*.*"),
                ],
            )
            if chosen:
                path_var.set(chosen)
                mode_var.set("video")

        tk.Button(
            picker_row,
            text="Browse Video / Image...",
            command=browse_file,
            bg=COLORS["primary"],
            fg="white",
            activebackground=COLORS["primary_dark"],
            activeforeground="white",
            relief="flat",
            font=("Arial", 10, "bold"),
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side="right")

        tk.Radiobutton(
            card,
            text="Demo / Simulation Mode (preview Live Dashboard without a video file)",
            variable=mode_var,
            value="simulation",
            bg=COLORS["card"],
            fg=COLORS["text"],
            font=("Arial", 10),
            activebackground=COLORS["card"],
        ).pack(anchor="w", pady=(8, 0))

        err_lbl = tk.Label(
            card, text="", bg=COLORS["card"], fg=COLORS["red"], font=("Arial", 9)
        )
        err_lbl.pack(anchor="w", pady=(10, 0))

        def start_monitoring():
            chosen_mode = mode_var.get()
            chosen_path = path_var.get().strip().strip('"')
            if chosen_mode == "video":
                ok, err = validate_media_file(chosen_path)
                if not ok:
                    err_lbl.config(text=err)
                    return
            self.source_mode = chosen_mode
            self.selected_video_path = chosen_path if chosen_mode == "video" else ""
            if self.on_complete is not None:
                self.on_complete(
                    {
                        "guards": load_guards(self.guards_path),
                        "gates": load_gates(self.guards_path),
                        "video_path": self.selected_video_path,
                        "mode": self.source_mode,
                    }
                )

        footer = tk.Frame(self.body, bg=COLORS["bg"])
        footer.pack(fill="x", pady=(12, 0))
        tk.Button(
            footer,
            text="<- Back to Guards",
            command=self._show_step3_cards,
            bg="#ffffff",
            fg=COLORS["text"],
            relief="solid",
            bd=1,
            font=("Arial", 10),
            padx=14,
            pady=7,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            footer,
            text="Start Crowd Monitoring & Open Dashboard ->",
            command=start_monitoring,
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


# Backward-compatible alias
GuardsRegistrationFrame = GuardsWizardFrame


# ---------------------------------------------------------------- Page 2 Extension: Email Status Panel
class GuardEmailStatusPanel(tk.Frame):
    """
    Dashboard extension showing:
      - Overall Email Sent Status badge (plus Mem 2's email_lbl sync)
      - Gate & Guard count summary
      - Gate-grouped cards for every registered guard's Name, Email, and Email Status
      - 'Select Video' and 'Edit Gates & Guards' buttons
    """

    def __init__(
        self,
        dashboard,
        guards_path=GUARDS_FILE,
        status_path=EMAIL_STATUS_FILE,
        monitor_status_path=MONITOR_STATUS_FILE,
        poll_ms=STATUS_POLL_MS,
        on_select_video=None,
    ):
        super().__init__(dashboard.root, bg=COLORS["bg"], padx=10, pady=4)
        self.dashboard = dashboard
        self.guards_path = guards_path
        self.status_path = status_path
        self.monitor_status_path = monitor_status_path
        self.poll_ms = poll_ms
        self.on_select_video = on_select_video
        self._last_signature = None
        self._monitor_handle = None
        self._reported_error_proc = None
        self._alert_in_progress = False
        self._last_alert_attempt = 0.0
        self._last_crowd_status = None
        previous_status = load_email_status(self.status_path, self.guards_path)
        if (
            previous_status.get("state") in {"SENT", "COOLDOWN", "FAILED"}
            and previous_status.get("crowd_status") in {"NEAR CAPACITY", "OVERCROWDED"}
        ):
            updated_at = previous_status.get("updated_at")
            if updated_at:
                try:
                    elapsed = (datetime.now() - datetime.fromisoformat(updated_at)).total_seconds()
                    if 0 <= elapsed < ALERT_COOLDOWN_SECONDS:
                        self._last_alert_attempt = time.monotonic() - elapsed
                except (TypeError, ValueError):
                    logger.warning("Ignoring invalid email status timestamp: %r", updated_at)

        self._build()
        self.pack(fill="x", pady=(0, 10))
        self._poll()

    def set_monitor_handle(self, handle):
        self._monitor_handle = handle
        self._reported_error_proc = None
        self.refresh()

    def _build(self):
        header = tk.Frame(self, bg=COLORS["bg"])
        header.pack(fill="x", pady=(0, 4))

        tk.Label(
            header,
            text="Gates, Guards & Email Alert Status",
            bg=COLORS["bg"],
            fg=COLORS["text"],
            font=("Arial", 10, "bold"),
        ).pack(side="left")

        self.summary_badge = tk.Label(
            header,
            text="0 Gates | 0 Guards",
            bg="#e8f4fd",
            fg=COLORS["primary_dark"],
            font=("Arial", 8, "bold"),
            padx=7,
            pady=2,
        )
        self.summary_badge.pack(side="left", padx=(8, 6))

        self.overall_badge = tk.Label(
            header,
            text="NOT SENT",
            bg=COLORS["slate_bg"],
            fg=COLORS["secondary"],
            font=("Arial", 9, "bold"),
            padx=8,
            pady=2,
        )
        self.overall_badge.pack(side="left")

        tk.Button(
            header,
            text="Email Settings",
            command=self.open_email_settings,
            bg="#ffffff",
            fg=COLORS["primary_dark"],
            activebackground="#ecf0f1",
            relief="solid",
            bd=1,
            font=("Arial", 9, "bold"),
            padx=10,
            pady=2,
            cursor="hand2",
        ).pack(side="right", padx=(0, 6))

        tk.Button(
            header,
            text="Edit Gates & Guards",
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

        if self.on_select_video is not None:
            tk.Button(
                header,
                text="Select Video",
                command=self.on_select_video,
                bg="#ffffff",
                fg=COLORS["green"],
                activebackground="#ecf0f1",
                relief="solid",
                bd=1,
                font=("Arial", 9, "bold"),
                padx=10,
                pady=2,
                cursor="hand2",
            ).pack(side="right", padx=(0, 6))

        video_bar = tk.Frame(self, bg=COLORS["bg"])
        video_bar.pack(fill="x", pady=(0, 6))
        self.video_status_lbl = tk.Label(
            video_bar,
            text="Video Monitor: Idle",
            bg=COLORS["slate_bg"],
            fg=COLORS["secondary"],
            font=("Arial", 8, "bold"),
            padx=8,
            pady=2,
            anchor="w",
        )
        self.video_status_lbl.pack(fill="x")

        self.cards_container = tk.Frame(self, bg=COLORS["bg"])
        self.cards_container.pack(fill="x")

    def _render_gate_cards(self, gates):
        for child in self.cards_container.winfo_children():
            child.destroy()

        if not gates:
            tk.Label(
                self.cards_container,
                text="No gates/guards registered yet. Click 'Edit Gates & Guards' to configure.",
                bg=COLORS["card"],
                fg=COLORS["muted"],
                font=("Arial", 9),
                pady=10,
                highlightbackground=COLORS["border"],
                highlightthickness=1,
            ).pack(fill="x")
            return

        total_guards = sum(len(g["guards"]) for g in gates)
        if total_guards > 4:
            scroll_wrap, target = _make_scrollable_frame(
                self.cards_container, height=130, bg=COLORS["bg"]
            )
            scroll_wrap.pack(fill="x")
        else:
            target = self.cards_container

        cols = 4
        grid = tk.Frame(target, bg=COLORS["bg"])
        grid.pack(fill="x")
        for c in range(cols):
            grid.columnconfigure(c, weight=1, uniform="dash_guard_col")

        slot = 0
        for gate in gates:
            gate_name = gate.get("gate_name") or f"Gate {gate.get('gate_id', 1)}"
            for pos, g in enumerate(gate.get("guards", []), start=1):
                r = slot // cols
                c = slot % cols
                slot += 1

                box = tk.Frame(
                    grid,
                    bg=COLORS["card"],
                    highlightbackground=COLORS["border"],
                    highlightthickness=1,
                    padx=8,
                    pady=6,
                )
                box.grid(row=r, column=c, padx=3, pady=3, sticky="nsew")

                tk.Label(
                    box,
                    text=f"{gate_name} • Guard {pos}",
                    bg="#e8f4fd",
                    fg=COLORS["primary_dark"],
                    font=("Arial", 7, "bold"),
                    padx=4,
                    pady=1,
                    anchor="w",
                ).pack(anchor="w")

                tk.Label(
                    box,
                    text=_truncate(g.get("name", ""), 20),
                    bg=COLORS["card"],
                    fg=COLORS["text"],
                    font=("Arial", 9, "bold"),
                    anchor="w",
                ).pack(fill="x", pady=(2, 0))

                tk.Label(
                    box,
                    text=_truncate(g.get("email", ""), 23),
                    bg=COLORS["card"],
                    fg=COLORS["muted"],
                    font=("Arial", 8),
                    anchor="w",
                ).pack(fill="x")

                g_status = g.get("last_email_status", "Not sent yet")
                if g.get("email_sent"):
                    s_fg, s_bg = COLORS["green"], COLORS["green_bg"]
                elif "failed" in g_status.lower():
                    s_fg, s_bg = COLORS["red"], COLORS["red_bg"]
                elif "cooldown" in g_status.lower():
                    s_fg, s_bg = COLORS["amber"], COLORS["amber_bg"]
                else:
                    s_fg, s_bg = COLORS["secondary"], COLORS["slate_bg"]

                tk.Label(
                    box,
                    text=_truncate(g_status, 22),
                    bg=s_bg,
                    fg=s_fg,
                    font=("Arial", 8, "bold"),
                    padx=5,
                    pady=2,
                    anchor="w",
                ).pack(fill="x", pady=(4, 0))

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

        gates = load_gates(self.guards_path)
        total_guards = sum(len(g["guards"]) for g in gates)
        self.summary_badge.config(
            text=f"{len(gates)} Gate{'s' if len(gates) != 1 else ''} | {total_guards} Guard{'s' if total_guards != 1 else ''}"
        )

        self._refresh_video_status()

        signature = json.dumps(gates, sort_keys=True)
        if signature != self._last_signature:
            self._render_gate_cards(gates)
            self._last_signature = signature
        self._check_and_send_crowd_alert()

    def _refresh_video_status(self):
        dash_mode = ""
        if hasattr(self.dashboard, "mode"):
            try:
                dash_mode = self.dashboard.mode.get()
            except tk.TclError:
                dash_mode = ""

        if dash_mode.startswith("Simulation"):
            self.video_status_lbl.config(
                text="Video Monitor: Demo / Simulation Mode active",
                fg=COLORS["primary_dark"],
                bg="#e8f4fd",
            )
            return

        if self._monitor_handle is not None:
            rc = self._monitor_handle.poll()
            if rc is not None and rc != 0:
                err_text = (
                    self._monitor_handle.get_error_message()
                    or load_monitor_status(self.monitor_status_path).get("message")
                    or f"Video monitor exited with code {rc}."
                )
                self.video_status_lbl.config(
                    text=_truncate(f"Video Monitor Error: {err_text}", 92),
                    fg=COLORS["red"],
                    bg=COLORS["red_bg"],
                )
                if self._reported_error_proc is not self._monitor_handle:
                    self._reported_error_proc = self._monitor_handle
                    logger.error("MEM 1 monitor exited with code %s: %s", rc, err_text)
                    messagebox.showerror("Crowd Monitor Error", err_text, parent=self.dashboard.root)
                return

        m_status = load_monitor_status(self.monitor_status_path)
        m_state = m_status.get("state", "IDLE")
        m_msg = m_status.get("message") or "Idle"
        style_map = {
            "STARTING": (COLORS["amber"], COLORS["amber_bg"]),
            "RUNNING": (COLORS["green"], COLORS["green_bg"]),
            "COMPLETED": (COLORS["primary_dark"], "#e8f4fd"),
            "ERROR": (COLORS["red"], COLORS["red_bg"]),
        }
        v_fg, v_bg = style_map.get(m_state, (COLORS["secondary"], COLORS["slate_bg"]))
        self.video_status_lbl.config(
            text=_truncate(f"Video Monitor: {m_msg}", 92),
            fg=v_fg,
            bg=v_bg,
        )

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            self.refresh()
        except Exception:
            logger.exception("Error refreshing GuardEmailStatusPanel during poll")
        if self.winfo_exists():
            self.after(self.poll_ms, self._poll)

    def _check_and_send_crowd_alert(self):
        if self._alert_in_progress:
            return

        count = getattr(self.dashboard, "count", None)
        capacity = getattr(self.dashboard, "max_capacity", None)
        if count is None:
            try:
                with open(LIVE_COUNT_FILE, "r", encoding="utf-8") as file:
                    count = max(int(float(file.read().strip().split()[0])), 0)
            except (OSError, ValueError, IndexError):
                count = None
        if not capacity or capacity <= 0:
            capacity_data = _read_json_safe(os.path.join(BASE_DIR, "max_capacity.json"))
            capacity = (
                capacity_data.get("max_capacity")
                if isinstance(capacity_data, dict)
                else None
            )
        if count is None or not capacity or capacity <= 0:
            return

        if get_status is not None:
            crowd_status, occupancy = get_status(int(count), int(capacity))
        else:
            occupancy = 100.0 * int(count) / int(capacity)
            crowd_status = (
                "OVERCROWDED" if occupancy >= 100
                else "NEAR CAPACITY" if occupancy >= 75
                else "SAFE"
            )
        if crowd_status not in {"NEAR CAPACITY", "OVERCROWDED"}:
            self._last_crowd_status = None
            return

        now = time.monotonic()
        if now - self._last_alert_attempt < ALERT_COOLDOWN_SECONDS:
            if self._last_crowd_status != "COOLDOWN":
                self._last_crowd_status = "COOLDOWN"
                update_email_status(
                    self.dashboard,
                    sent=False,
                    state="COOLDOWN",
                    recipients=get_guard_emails(self.guards_path),
                    crowd_status=crowd_status,
                    status_path=self.status_path,
                    guards_path=self.guards_path,
                )
            return

        recipients = get_guard_emails(self.guards_path)
        try:
            smtp = load_smtp_config()
        except ValueError as exc:
            smtp = {}
            config_error = str(exc)
        else:
            config_error = ""
        missing_settings = []
        if not recipients:
            missing_settings.append("registered guard email addresses")
        if not smtp.get("host") or not smtp.get("sender") or not smtp.get("password"):
            missing_settings.append("SMTP settings in Email Settings")
        if config_error:
            missing_settings.append(config_error)
        if missing_settings:
            if self._last_crowd_status != "CONFIGURATION_ERROR":
                self._last_crowd_status = "CONFIGURATION_ERROR"
                update_email_status(
                    self.dashboard,
                    sent=False,
                    state="FAILED",
                    message="Automatic alert not sent: configure " + " and ".join(missing_settings) + ".",
                    recipients=recipients,
                    crowd_status=crowd_status,
                    status_path=self.status_path,
                    guards_path=self.guards_path,
                )
            return

        self._alert_in_progress = True
        self._last_alert_attempt = now
        self._last_crowd_status = crowd_status

        def send_alert():
            per_guard = []
            try:
                send_guard_alert_email(
                    recipients,
                    crowd_status,
                    int(count),
                    int(capacity),
                    occupancy,
                    config=smtp,
                )
                per_guard = [{"email": address, "sent": True} for address in recipients]
                sent = True
                state = "SENT"
                message = ""
            except Exception as exc:
                logger.exception("Automatic crowd alert email failed")
                per_guard = [
                    {"email": address, "sent": False, "error": str(exc)}
                    for address in recipients
                ]
                sent = False
                state = "FAILED"
                message = f"Email failed to send: {exc}"

            def finish():
                self._alert_in_progress = False
                update_email_status(
                    self.dashboard,
                    sent=sent,
                    state=state,
                    message=message,
                    recipients=recipients,
                    crowd_status=crowd_status,
                    per_guard=per_guard,
                    status_path=self.status_path,
                    guards_path=self.guards_path,
                )

            try:
                self.dashboard.root.after(0, finish)
            except tk.TclError:
                self._alert_in_progress = False

        threading.Thread(target=send_alert, daemon=True).start()

    def open_email_settings(self):
        win = tk.Toplevel(self.dashboard.root)
        win.title("Automatic Guard Email Settings")
        win.configure(bg=COLORS["bg"])
        win.resizable(False, False)
        win.transient(self.dashboard.root)
        win.grab_set()

        try:
            config = load_smtp_config()
        except ValueError as exc:
            logger.warning("Could not load SMTP settings: %s", exc)
            config = {"host": "", "port": 587, "sender": "", "username": "", "use_tls": True}

        fields = tk.Frame(win, bg=COLORS["bg"], padx=16, pady=14)
        fields.pack(fill="both", expand=True)
        values = {}
        for label, key, default, show in (
            ("SMTP Host", "host", config["host"], None),
            ("SMTP Port", "port", config["port"], None),
            ("Sender Email", "sender", config["sender"], None),
            ("SMTP Username", "username", config["username"], None),
            ("SMTP Password / App Password", "password", "", "*"),
        ):
            row = tk.Frame(fields, bg=COLORS["bg"])
            row.pack(fill="x", pady=3)
            tk.Label(row, text=label, width=24, anchor="w", bg=COLORS["bg"]).pack(side="left")
            value = tk.StringVar(value=str(default))
            tk.Entry(row, textvariable=value, width=38, show=show).pack(side="left")
            values[key] = value

        tls_var = tk.BooleanVar(value=bool(config["use_tls"]))
        tk.Checkbutton(
            fields,
            text="Use STARTTLS",
            variable=tls_var,
            bg=COLORS["bg"],
            activebackground=COLORS["bg"],
        ).pack(anchor="w", pady=(8, 4))

        def save():
            settings = {
                "host": values["host"].get().strip(),
                "port": values["port"].get().strip(),
                "sender": values["sender"].get().strip(),
                "username": values["username"].get().strip(),
                "password": values["password"].get(),
                "use_tls": tls_var.get(),
            }
            try:
                save_smtp_config(settings)
            except (OSError, ValueError) as exc:
                messagebox.showerror("Invalid Email Settings", str(exc), parent=win)
                return
            win.destroy()
            messagebox.showinfo(
                "Email Settings Saved",
                "The SMTP password is kept only for this application session. "
                "Enter it again after restarting the application.",
                parent=self.dashboard.root,
            )

        tk.Button(
            fields,
            text="Save Email Settings",
            command=save,
            bg=COLORS["green"],
            fg="white",
            activebackground="#17823c",
            relief="flat",
            font=("Arial", 10, "bold"),
            padx=12,
            pady=6,
        ).pack(pady=(10, 0))

    def open_edit_modal(self):
        win = tk.Toplevel(self.dashboard.root)
        win.title("Edit Gates & Registered Guards")
        win.configure(bg=COLORS["bg"])
        win.resizable(False, False)
        win.transient(self.dashboard.root)
        win.grab_set()

        def on_saved(_result):
            self._last_signature = None
            self.refresh()
            win.destroy()

        wizard = GuardsWizardFrame(
            win,
            guards_path=self.guards_path,
            include_video_step=False,
            on_complete=on_saved,
        )
        wizard.pack(fill="both", expand=True)


def attach_email_status_to_dashboard(
    dashboard,
    guards_path=GUARDS_FILE,
    status_path=EMAIL_STATUS_FILE,
    monitor_status_path=MONITOR_STATUS_FILE,
    poll_ms=STATUS_POLL_MS,
    on_select_video=None,
):
    """Attach Mem 3's Gate/Guard & Email Sent Status panel onto an existing Mem 2 Dashboard."""
    panel = getattr(dashboard, "_mem3_status_panel", None)
    if panel is not None and panel.winfo_exists():
        panel.refresh()
        return panel
    panel = GuardEmailStatusPanel(
        dashboard,
        guards_path=guards_path,
        status_path=status_path,
        monitor_status_path=monitor_status_path,
        poll_ms=poll_ms,
        on_select_video=on_select_video,
    )
    dashboard._mem3_status_panel = panel
    return panel


# ---------------------------------------------------------------- Phase 1 Launcher
class MonitorProcessHandle:
    """Wraps the MEM 1 subprocess, draining stderr in a daemon thread."""

    def __init__(self, proc):
        self.proc = proc
        self._stderr_lines = []
        self._lock = threading.Lock()
        if proc.stderr is not None:
            t = threading.Thread(target=self._drain_stderr, daemon=True)
            t.start()

    def _drain_stderr(self):
        try:
            for line in self.proc.stderr:
                clean = line.strip()
                if clean:
                    with self._lock:
                        self._stderr_lines.append(clean)
                        if len(self._stderr_lines) > 20:
                            self._stderr_lines.pop(0)
        except OSError:
            pass

    def poll(self):
        return self.proc.poll()

    def terminate(self):
        if self.proc.poll() is None:
            self.proc.terminate()

    def get_error_message(self):
        with self._lock:
            return self._stderr_lines[-1] if self._stderr_lines else ""


def start_crowd_monitoring(
    video_path,
    phase1_script=PHASE1_SCRIPT,
    hold_on_end=True,
    live_count_path=LIVE_COUNT_FILE,
    monitor_status_path=MONITOR_STATUS_FILE,
):
    """
    Launch MEM 1 (phase1_crowd_monitor.py) with the selected video/image path.
    Returns a MonitorProcessHandle, or None if unavailable.
    """
    ok, err = validate_media_file(video_path)
    if not ok:
        raise ValueError(err)
    if not os.path.exists(phase1_script):
        return None

    # Clear stale live_count.txt so Dashboard waits for fresh MEM 1 detections
    try:
        if os.path.exists(live_count_path):
            os.remove(live_count_path)
    except OSError:
        pass

    _atomic_write_json(
        monitor_status_path,
        {
            "state": "STARTING",
            "message": f"Starting monitor for {os.path.basename(video_path)}...",
            "input": video_path,
            "updated_at": time.time(),
        },
    )

    cmd = [sys.executable, phase1_script, video_path]
    if hold_on_end:
        cmd.append("--hold-on-end")

    logger.info("Launching MEM 1 crowd monitor: %s", cmd)
    proc = subprocess.Popen(
        cmd,
        cwd=os.path.dirname(os.path.abspath(phase1_script)),
        stderr=subprocess.PIPE,
        text=True,
    )
    return MonitorProcessHandle(proc)


# ---------------------------------------------------------------- entrypoints
def run_guards_registration(guards_path=GUARDS_FILE, include_video_step=False):
    """
    Open the Gate -> Guards per Gate -> Guard Cards registration wizard.
    Returns saved guard dicts (when include_video_step=False) or setup dict
    {"guards", "gates", "video_path", "mode"} when include_video_step=True.
    """
    result = {"payload": None}
    root = tk.Tk()
    root.title("Smart Crowd Management - Gates & Guards Registration")
    root.configure(bg=COLORS["bg"])
    root.resizable(False, False)
    root.geometry("680x560")

    def on_complete(data):
        result["payload"] = data
        root.quit()

    def on_cancel():
        root.quit()

    wizard = GuardsWizardFrame(
        root,
        guards_path=guards_path,
        include_video_step=include_video_step,
        on_complete=on_complete,
    )
    wizard.pack(fill="both", expand=True)
    root.protocol("WM_DELETE_WINDOW", on_cancel)
    root.mainloop()
    try:
        root.destroy()
    except tk.TclError:
        pass

    if result["payload"] is None:
        return None
    return result["payload"] if include_video_step else result["payload"]["guards"]


def launch_app(
    count_provider=None,
    capacity_provider=None,
    guards_path=GUARDS_FILE,
    status_path=EMAIL_STATUS_FILE,
    monitor_status_path=MONITOR_STATUS_FILE,
    live_count_path=LIVE_COUNT_FILE,
    phase1_script=PHASE1_SCRIPT,
):
    """
    Full launch sequence:
      1. Complete Gate & Guard registration and video/simulation selection first.
      2. Create the Tkinter root and MEM 2 Dashboard immediately after registration.
      3. Attach MEM 3 Guard / Email / Video Monitor status panel (polling active).
      4. Start MEM 1 video processing non-blocking via root.after() so Dashboard
         remains visible and synchronized from start to completion.
    """
    if Dashboard is None:
        raise ImportError("mem2dashboard.py must be available alongside mem3guards.py.")

    setup = run_guards_registration(guards_path=guards_path, include_video_step=True)
    if not setup:
        logger.info("Setup cancelled by user; Dashboard not launched.")
        return None

    monitor_procs = []
    root = None
    try:
        # Step 2: Create Tkinter root and MEM 2 Dashboard immediately after registration
        root = tk.Tk()
        dash = Dashboard(
            root,
            count_provider=count_provider,
            capacity_provider=capacity_provider,
        )
        if setup.get("mode") == "simulation" and hasattr(dash, "mode"):
            dash.mode.set("Simulation (demo)")

        def stop_active_monitors():
            for handle in monitor_procs:
                try:
                    handle.terminate()
                except OSError as exc:
                    logger.warning("Could not terminate monitor process: %s", exc)

        def start_monitor_for_path(media_path):
            ok, err = validate_media_file(media_path)
            if not ok:
                logger.error("Invalid media file '%s': %s", media_path, err)
                messagebox.showerror("Invalid Media File", err, parent=root)
                return None

            stop_active_monitors()
            if hasattr(dash, "mode"):
                dash.mode.set("Live (live_count.txt)")

            try:
                handle = start_crowd_monitoring(
                    media_path,
                    phase1_script=phase1_script,
                    live_count_path=live_count_path,
                    monitor_status_path=monitor_status_path,
                )
            except Exception as exc:
                logger.exception("Failed to launch MEM 1 crowd monitor for %s", media_path)
                messagebox.showwarning(
                    "Crowd Monitor Launch",
                    f"Could not start phase1_crowd_monitor.py automatically:\n{exc}\n\nOpening Dashboard anyway.",
                    parent=root,
                )
                return None

            if handle is None:
                logger.warning("MEM 1 script missing at %s", phase1_script)
                messagebox.showwarning(
                    "Monitor Script Missing",
                    f"Could not find {os.path.basename(phase1_script)}.",
                    parent=root,
                )
                return None

            monitor_procs.append(handle)
            panel.set_monitor_handle(handle)
            logger.info("MEM 1 monitor running (pid=%s) for %s", handle.proc.pid, media_path)
            return handle

        def pick_and_start_video():
            chosen = filedialog.askopenfilename(
                parent=root,
                title="Select a video or image for crowd monitoring",
                filetypes=[
                    (
                        "Videos and images",
                        "*.mp4 *.avi *.mov *.mkv *.wmv *.jpg *.jpeg *.png *.bmp *.tif *.tiff",
                    ),
                    ("Video files", "*.mp4 *.avi *.mov *.mkv *.wmv"),
                    ("Image files", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff"),
                    ("All files", "*.*"),
                ],
            )
            if chosen:
                start_monitor_for_path(chosen)

        # Step 3: Attach MEM 3 Guard / Email / Video Monitor status panel before realizing geometry
        panel = attach_email_status_to_dashboard(
            dash,
            guards_path=guards_path,
            status_path=status_path,
            monitor_status_path=monitor_status_path,
            on_select_video=pick_and_start_video if os.path.exists(phase1_script) else None,
        )

        root.update_idletasks()
        root.deiconify()
        root.lift()

        # Step 4: Start MEM 1 non-blocking after Dashboard is rendered & polling
        if setup.get("mode") == "video" and setup.get("video_path"):
            root.after(150, lambda p=setup["video_path"]: start_monitor_for_path(p))

        def on_close():
            stop_active_monitors()
            root.destroy()

        root.protocol("WM_DELETE_WINDOW", on_close)
        root.mainloop()
        return dash
    except Exception as exc:
        logger.exception("Failed while initializing or running the Live Dashboard")
        try:
            messagebox.showerror(
                "Dashboard Launch Error",
                f"Failed to launch the Live Dashboard:\n{exc}",
                parent=root,
            )
        except Exception:
            pass
        raise


def main():
    try:
        launch_app()
    except Exception:
        logger.exception("Fatal error in mem3guards.main()")
        raise


if __name__ == "__main__":
    main()
