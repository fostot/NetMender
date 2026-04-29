from __future__ import annotations

import ctypes
import ipaddress
import math
import os
import queue
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

import customtkinter as ctk


APP_NAME = "NetMender"
DEFAULT_TARGET = "nvidia.com"
AUTO_REPAIR_FLAG = "--run-deep-repair"
AUTO_DNS_PROVIDER_FLAG = "--apply-dns-provider"
AUTO_DNS_INTERFACE_FLAG = "--apply-dns-interface"
CREATE_NO_WINDOW = 0x08000000
PING_HEADER_OVERHEAD = 28
FLAT_RADIUS = 0
SIDEBAR_WIDTH = 300
DEFAULT_DNS_PROVIDER = "Cloudflare"
AUTO_DNS_PROVIDER = "Automatic (DHCP)"
BEST_DNS_PROVIDER = "Best (Auto Benchmark)"
ALL_CONNECTED_INTERFACES = "All Connected Adapters"

BG = "#1A1A1A"
SURFACE = "#232323"
SURFACE_ALT = "#2D2D2D"
BORDER = "#3A3A3A"
ACCENT = "#FF8C00"
PRIMARY_BUTTON = "#C96F00"
PRIMARY_BUTTON_HOVER = "#A85C00"
PRIMARY_TEXT = "#101010"
TEXT = "#E0E0E0"
MUTED = "#A7A7A7"
GOOD = "#4CAF50"
WARN = "#FFB74D"
BAD = "#F4511E"

REPAIR_SEQUENCE = (
    ["netsh", "winsock", "reset"],
    ["netsh", "int", "ip", "reset"],
    ["ipconfig", "/flushdns"],
    ["ipconfig", "/release"],
    ["ipconfig", "/renew"],
)

DNS_PROVIDERS: dict[str, dict[str, Any]] = {
    AUTO_DNS_PROVIDER: {
        "mode": "dhcp",
        "description": "Restore DNS assignment from DHCP on the selected adapter.",
        "ipv4": [],
        "ipv6": [],
    },
    BEST_DNS_PROVIDER: {
        "mode": "best",
        "description": "Benchmark public DNS providers from this machine and apply the fastest successful option.",
        "ipv4": [],
        "ipv6": [],
    },
    "Cloudflare": {
        "mode": "static",
        "description": "Low-latency public resolver with standard and IPv6 endpoints.",
        "ipv4": ["1.1.1.1", "1.0.0.1"],
        "ipv6": ["2606:4700:4700::1111", "2606:4700:4700::1001"],
    },
    "Google Public DNS": {
        "mode": "static",
        "description": "Widely reachable Google recursive DNS service.",
        "ipv4": ["8.8.8.8", "8.8.4.4"],
        "ipv6": ["2001:4860:4860::8888", "2001:4860:4860::8844"],
    },
    "Quad9": {
        "mode": "static",
        "description": "Security-focused public DNS with malware filtering reputation.",
        "ipv4": ["9.9.9.9", "149.112.112.112"],
        "ipv6": ["2620:fe::fe", "2620:fe::9"],
    },
    "OpenDNS": {
        "mode": "static",
        "description": "Cisco OpenDNS recursive resolvers for general public use.",
        "ipv4": ["208.67.222.222", "208.67.220.220"],
        "ipv6": ["2620:119:35::35", "2620:119:53::53"],
    },
}


def clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def quote_windows_arg(arg: str) -> str:
    if not arg or any(char in arg for char in " \t\""):
        escaped = arg.replace('"', r'\"')
        return f'"{escaped}"'
    return arg


def strip_auto_action_args(args: list[str]) -> list[str]:
    cleaned: list[str] = []
    index = 0
    while index < len(args):
        current = args[index]
        if current == AUTO_REPAIR_FLAG:
            index += 1
            continue
        if current in {AUTO_DNS_PROVIDER_FLAG, AUTO_DNS_INTERFACE_FLAG}:
            index += 2
            continue
        cleaned.append(current)
        index += 1
    return cleaned


def get_runtime_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


class GaugeCard(ctk.CTkFrame):
    def __init__(self, master: Any, title: str) -> None:
        super().__init__(
            master,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        self.grid_columnconfigure(0, weight=1)

        self.title_label = ctk.CTkLabel(
            self,
            text=title,
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=15, weight="bold"),
        )
        self.title_label.grid(row=0, column=0, sticky="w", padx=18, pady=(16, 4))

        self.value_label = ctk.CTkLabel(
            self,
            text="--",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=30, weight="bold"),
        )
        self.value_label.grid(row=1, column=0, sticky="w", padx=18)

        self.detail_label = ctk.CTkLabel(
            self,
            text="Waiting for telemetry",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=13),
        )
        self.detail_label.grid(row=2, column=0, sticky="w", padx=18, pady=(2, 12))

        self.gauge = ctk.CTkProgressBar(
            self,
            height=12,
            corner_radius=FLAT_RADIUS,
            progress_color=ACCENT,
            fg_color="#353535",
        )
        self.gauge.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 18))
        self.gauge.set(0.0)

    def set_metric(self, value_text: str, ratio: float, detail: str, color: str) -> None:
        self.value_label.configure(text=value_text, text_color=color)
        self.detail_label.configure(text=detail, text_color=color if detail else MUTED)
        self.gauge.configure(progress_color=color)
        self.gauge.set(clamp(ratio, 0.0, 1.0))


class NetMender(ctk.CTk):
    def __init__(
        self,
        autorun_repair: bool = False,
        autorun_dns_provider: str | None = None,
        autorun_dns_interface: str | None = None,
    ) -> None:
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_widget_scaling(0.94)
        ctk.set_window_scaling(0.97)

        self.current_target = DEFAULT_TARGET
        self.stop_event = threading.Event()
        self.ui_queue: queue.Queue[tuple[Any, tuple[Any, ...], dict[str, Any]]] = queue.Queue()
        self.operation_lock = threading.Lock()
        self.file_log_lock = threading.Lock()
        self.available_dns_interfaces: list[str] = []
        self.runtime_dir = get_runtime_base_dir()
        self.logs_dir = self.runtime_dir / "Logs"
        self.active_log_path = self.logs_dir / "Active.log"
        self.history_log_path = self.logs_dir / "History.log"
        self.pid = str(os.getpid())
        self.launched_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self.current_operation = ""
        self.last_command = ""
        self.last_event = ""
        self.current_status_text = "Idle"
        self.busy = False

        self.host_var = tk.StringVar(value=DEFAULT_TARGET)
        self.host_var.trace_add("write", self._on_target_changed)
        self.status_var = tk.StringVar(value="Idle")
        self.summary_var = tk.StringVar(value="Run diagnostics to isolate download failures.")
        self.admin_var = tk.StringVar(value="Checking privileges...")
        self.dns_provider_var = tk.StringVar(value=DEFAULT_DNS_PROVIDER)
        self.dns_provider_var.trace_add("write", self._on_dns_provider_changed)
        self.dns_interface_var = tk.StringVar(value=ALL_CONNECTED_INTERFACES)
        self.dns_interface_var.trace_add("write", self._on_dns_interface_changed)
        self.dns_provider_details_var = tk.StringVar(value="")
        self.dns_current_var = tk.StringVar(value="Scanning connected adapters...")

        self.report_cache = ""
        self.output_history: list[str] = []
        self.event_history: list[str] = []
        self.task_buttons: list[ctk.CTkButton] = []
        self.pages: dict[str, ctk.CTkFrame] = {}
        self.nav_buttons: dict[str, ctk.CTkButton] = {}
        self.initialize_log_files()

        self.title(APP_NAME)
        self.geometry("1380x820")
        self.minsize(1180, 720)
        self.configure(fg_color=BG)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.grid_columnconfigure(0, minsize=SIDEBAR_WIDTH)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_main_area()
        self._build_pages()
        self.show_page("Dashboard")
        self._refresh_admin_state()
        self._on_dns_provider_changed()

        self.after(100, self._drain_ui_queue)
        self._start_health_monitor()
        self.refresh_dns_interfaces(announce=False)

        self.append_output(f"{APP_NAME} initialized. Target host: {self.current_target}")
        self.append_event("Application ready.")

        if autorun_repair:
            self.after(900, lambda: self.start_deep_repair(prompt=False))
        elif autorun_dns_provider:
            self.after(
                1200,
                lambda: self.start_apply_dns(
                    prompt=False,
                    provider_name=autorun_dns_provider,
                    interface_name=autorun_dns_interface or ALL_CONNECTED_INTERFACES,
                ),
            )

    def initialize_log_files(self) -> None:
        try:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            return

        self.append_history_log("SYSTEM", f"{APP_NAME} launched (PID {self.pid}) in {self.runtime_dir}")
        self.write_active_log()

    @staticmethod
    def normalize_log_value(value: str) -> str:
        compact = re.sub(r"\s+", " ", value.strip())
        return compact if compact else "-"

    def append_history_log(self, category: str, message: str) -> None:
        if not self.history_log_path:
            return

        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [{category}] {message}\n"
        try:
            with self.file_log_lock:
                with self.history_log_path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
        except Exception:
            return

    def write_active_log(self) -> None:
        fields = {
            "App": APP_NAME,
            "Updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "PID": self.pid,
            "Busy": "YES" if self.busy else "NO",
            "Status": self.current_status_text,
            "CurrentOperation": self.current_operation,
            "LastCommand": self.last_command,
            "LastEvent": self.last_event,
            "TargetHost": self.current_target,
            "Executable": str(Path(sys.executable).resolve() if getattr(sys, "frozen", False) else Path(__file__).resolve()),
            "BaseDir": str(self.runtime_dir),
            "Launched": self.launched_at,
        }

        lines = [f"{key}={self.normalize_log_value(str(value))}" for key, value in fields.items()]
        try:
            with self.file_log_lock:
                self.active_log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            return

    def _build_sidebar(self) -> None:
        sidebar = ctk.CTkFrame(
            self,
            width=SIDEBAR_WIDTH,
            fg_color="#171717",
            corner_radius=FLAT_RADIUS,
            border_width=0,
        )
        sidebar.grid(row=0, column=0, sticky="nsw")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(6, weight=1)

        title = ctk.CTkLabel(
            sidebar,
            text=APP_NAME,
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=30, weight="bold"),
        )
        title.grid(row=0, column=0, sticky="w", padx=22, pady=(24, 0))

        subtitle = ctk.CTkLabel(
            sidebar,
            text="Forged Steel Network Repair",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=13),
        )
        subtitle.grid(row=1, column=0, sticky="w", padx=22, pady=(0, 20))

        for row, page_name in enumerate(("Dashboard", "Diagnostics", "Repair", "Logs"), start=2):
            button = ctk.CTkButton(
                sidebar,
                text=page_name,
                anchor="center",
                height=44,
                corner_radius=FLAT_RADIUS,
                fg_color="transparent",
                hover_color="#2B2B2B",
                text_color=TEXT,
                border_width=1,
                border_color=BORDER,
                command=lambda value=page_name: self.show_page(value),
            )
            button.grid(row=row, column=0, sticky="ew", padx=18, pady=6)
            self.nav_buttons[page_name] = button

        status_frame = ctk.CTkFrame(
            sidebar,
            fg_color="#1F1F1F",
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        status_frame.grid(row=7, column=0, sticky="sew", padx=18, pady=(12, 18))
        status_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            status_frame,
            text="Session Status",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 6))

        self.admin_badge = ctk.CTkLabel(
            status_frame,
            textvariable=self.admin_var,
            text_color=TEXT,
            fg_color=SURFACE_ALT,
            corner_radius=FLAT_RADIUS,
            padx=10,
            pady=8,
            justify="center",
            wraplength=230,
            font=ctk.CTkFont(family="Bahnschrift", size=13, weight="bold"),
        )
        self.admin_badge.grid(row=1, column=0, sticky="ew", padx=14, pady=6)

        self.status_badge = ctk.CTkLabel(
            status_frame,
            textvariable=self.status_var,
            text_color=TEXT,
            fg_color=SURFACE_ALT,
            corner_radius=FLAT_RADIUS,
            padx=10,
            pady=8,
            justify="center",
            wraplength=230,
            font=ctk.CTkFont(family="Bahnschrift", size=13, weight="bold"),
        )
        self.status_badge.grid(row=2, column=0, sticky="ew", padx=14, pady=(6, 10))

        self.target_badge = ctk.CTkLabel(
            status_frame,
            text=f"Target: {self.current_target}",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=12),
        )
        self.target_badge.grid(row=3, column=0, sticky="w", padx=14, pady=(0, 12))

    def _build_main_area(self) -> None:
        self.main_area = ctk.CTkFrame(self, fg_color=BG, corner_radius=FLAT_RADIUS)
        self.main_area.grid(row=0, column=1, sticky="nsew")
        self.main_area.grid_columnconfigure(0, weight=1)
        self.main_area.grid_rowconfigure(0, weight=3)
        self.main_area.grid_rowconfigure(1, weight=2)

        self.page_stack = ctk.CTkFrame(self.main_area, fg_color=BG, corner_radius=FLAT_RADIUS)
        self.page_stack.grid(row=0, column=0, sticky="nsew", padx=(14, 18), pady=(16, 10))
        self.page_stack.grid_columnconfigure(0, weight=1)
        self.page_stack.grid_rowconfigure(0, weight=1)

        terminal_shell = ctk.CTkFrame(
            self.main_area,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        terminal_shell.grid(row=1, column=0, sticky="nsew", padx=(14, 18), pady=(10, 18))
        terminal_shell.grid_columnconfigure(0, weight=1)
        terminal_shell.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            terminal_shell,
            text="Live Output",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 10))

        self.output_box = ctk.CTkTextbox(
            terminal_shell,
            fg_color="#111111",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            corner_radius=FLAT_RADIUS,
            wrap="word",
            font=ctk.CTkFont(family="Cascadia Mono", size=13),
        )
        self.output_box.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        self.output_box.insert("end", "Live command output will appear here.\n")
        self.output_box.configure(state="disabled")

    def _build_pages(self) -> None:
        self.pages["Dashboard"] = self._build_dashboard_page()
        self.pages["Diagnostics"] = self._build_diagnostics_page()
        self.pages["Repair"] = self._build_repair_page()
        self.pages["Logs"] = self._build_logs_page()

    def _build_dashboard_page(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self.page_stack, fg_color=BG, corner_radius=FLAT_RADIUS)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.grid_columnconfigure((0, 1, 2), weight=1)
        frame.grid_rowconfigure(3, weight=1)

        ctk.CTkLabel(
            frame,
            text="Network Overview",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=30, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(0, 2))

        ctk.CTkLabel(
            frame,
            text="Real-time indicators for latency, packet loss, and DNS integrity.",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=14),
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 18))

        quick_button = ctk.CTkButton(
            frame,
            text="Run Full Diagnostics",
            fg_color=PRIMARY_BUTTON,
            hover_color=PRIMARY_BUTTON_HOVER,
            text_color=PRIMARY_TEXT,
            width=190,
            height=40,
            corner_radius=FLAT_RADIUS,
            command=self.start_full_diagnostics,
        )
        quick_button.grid(row=1, column=2, sticky="e", padx=8, pady=(0, 18))
        self.task_buttons.append(quick_button)

        self.latency_card = GaugeCard(frame, "Latency")
        self.latency_card.grid(row=2, column=0, sticky="nsew", padx=8, pady=8)

        self.loss_card = GaugeCard(frame, "Packet Loss")
        self.loss_card.grid(row=2, column=1, sticky="nsew", padx=8, pady=8)

        self.dns_card = GaugeCard(frame, "DNS Health")
        self.dns_card.grid(row=2, column=2, sticky="nsew", padx=8, pady=8)

        summary_frame = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        summary_frame.grid(row=3, column=0, columnspan=3, sticky="nsew", padx=8, pady=(10, 8))
        summary_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            summary_frame,
            text="Root Cause Signal",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 6))

        self.summary_label = ctk.CTkLabel(
            summary_frame,
            textvariable=self.summary_var,
            justify="left",
            text_color=MUTED,
            wraplength=980,
            font=ctk.CTkFont(family="Bahnschrift", size=14),
        )
        self.summary_label.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 18))

        return frame

    def _build_diagnostics_page(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self.page_stack, fg_color=BG, corner_radius=FLAT_RADIUS)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(4, weight=1)

        ctk.CTkLabel(
            frame,
            text="Diagnostic Engine",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=30, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=8, pady=(0, 2))

        ctk.CTkLabel(
            frame,
            text="Target a failing download hostname and run root-cause tests without blocking the UI.",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=14),
        ).grid(row=1, column=0, sticky="w", padx=8, pady=(0, 18))

        control_bar = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        control_bar.grid(row=2, column=0, sticky="ew", padx=8, pady=(0, 10))
        control_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            control_bar,
            text="Host",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(18, 10), pady=16)

        host_entry = ctk.CTkEntry(
            control_bar,
            textvariable=self.host_var,
            height=38,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
            fg_color="#161616",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=14),
        )
        host_entry.grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=16)

        buttons = ctk.CTkFrame(frame, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="ew", padx=8)
        for column in range(5):
            buttons.grid_columnconfigure(column, weight=1)

        definitions = (
            ("Run Full Diagnostics", self.start_full_diagnostics),
            ("MTU Discovery", self.start_mtu_discovery),
            ("Stability Stress Test", self.start_stability_test),
            ("DNS Triple-Check", self.start_dns_check),
            ("TCP Handshake", self.start_tcp_handshake),
        )

        for column, (label, command) in enumerate(definitions):
            button = ctk.CTkButton(
                buttons,
                text=label,
                height=42,
                corner_radius=FLAT_RADIUS,
                fg_color=PRIMARY_BUTTON if column == 0 else SURFACE,
                hover_color=PRIMARY_BUTTON_HOVER if column == 0 else "#2C2C2C",
                text_color=PRIMARY_TEXT if column == 0 else TEXT,
                border_width=1,
                border_color=BORDER,
                command=command,
            )
            button.grid(row=0, column=column, sticky="ew", padx=4, pady=(0, 10))
            self.task_buttons.append(button)

        report_shell = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        report_shell.grid(row=4, column=0, sticky="nsew", padx=8, pady=(0, 8))
        report_shell.grid_columnconfigure(0, weight=1)
        report_shell.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            report_shell,
            text="Diagnostic Report",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 10))

        self.report_box = ctk.CTkTextbox(
            report_shell,
            fg_color="#111111",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            corner_radius=FLAT_RADIUS,
            wrap="word",
            font=ctk.CTkFont(family="Cascadia Mono", size=13),
        )
        self.report_box.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        self.report_box.insert("end", "No diagnostic report generated yet.\n")
        self.report_box.configure(state="disabled")

        return frame

    def _build_repair_page(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self.page_stack, fg_color=BG, corner_radius=FLAT_RADIUS)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.grid_columnconfigure((0, 1), weight=1)
        frame.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(
            frame,
            text="Repair Suite",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=30, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 2))

        ctk.CTkLabel(
            frame,
            text="The Mender performs an elevated Winsock, IP stack, DNS, lease, and route rebuild.",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=14),
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 18))

        actions = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        actions.grid(row=2, column=0, sticky="nsew", padx=(8, 6), pady=8)
        actions.grid_columnconfigure(1, weight=1)
        actions.grid_rowconfigure(11, weight=1)

        ctk.CTkLabel(
            actions,
            text="Deep Repair Controls",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(16, 10))

        deep_button = ctk.CTkButton(
            actions,
            text="Deep Repair",
            height=46,
            corner_radius=FLAT_RADIUS,
            fg_color=PRIMARY_BUTTON,
            hover_color=PRIMARY_BUTTON_HOVER,
            text_color=PRIMARY_TEXT,
            command=self.start_deep_repair,
        )
        deep_button.grid(row=1, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 10))
        self.task_buttons.append(deep_button)

        refresh_button = ctk.CTkButton(
            actions,
            text="Refresh Admin State",
            height=42,
            corner_radius=FLAT_RADIUS,
            fg_color=SURFACE_ALT,
            hover_color="#343434",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            command=self._refresh_admin_state,
        )
        refresh_button.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 10))

        self.repair_note = ctk.CTkLabel(
            actions,
            text=(
                "This sequence will temporarily disrupt networking and requires a reboot after "
                "Winsock/IP reset. Route flushing has been removed from the default repair path "
                "because it can strand live sessions on multi-adapter systems. The app can "
                "self-elevate with UAC if administrator rights are not already present."
            ),
            justify="left",
            wraplength=430,
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=13),
        )
        self.repair_note.grid(row=3, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 18))

        ctk.CTkLabel(
            actions,
            text="DNS Provider Controls",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=4, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 10))

        ctk.CTkLabel(
            actions,
            text="Provider",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=13, weight="bold"),
        ).grid(row=5, column=0, sticky="w", padx=(18, 10), pady=(0, 10))

        self.dns_provider_menu = ctk.CTkOptionMenu(
            actions,
            variable=self.dns_provider_var,
            values=list(DNS_PROVIDERS),
            height=38,
            corner_radius=FLAT_RADIUS,
            fg_color=SURFACE_ALT,
            button_color=ACCENT,
            button_hover_color="#D97706",
            dropdown_fg_color="#202020",
            dropdown_hover_color="#2B2B2B",
            dropdown_text_color=TEXT,
            text_color=TEXT,
            dynamic_resizing=False,
            font=ctk.CTkFont(family="Bahnschrift", size=13),
        )
        self.dns_provider_menu.grid(row=5, column=1, sticky="ew", padx=(0, 18), pady=(0, 10))

        self.dns_provider_detail_label = ctk.CTkLabel(
            actions,
            textvariable=self.dns_provider_details_var,
            justify="left",
            wraplength=430,
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=12),
        )
        self.dns_provider_detail_label.grid(row=6, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 12))

        ctk.CTkLabel(
            actions,
            text="Adapter",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=13, weight="bold"),
        ).grid(row=7, column=0, sticky="w", padx=(18, 10), pady=(0, 10))

        self.dns_interface_menu = ctk.CTkOptionMenu(
            actions,
            variable=self.dns_interface_var,
            values=[ALL_CONNECTED_INTERFACES],
            height=38,
            corner_radius=FLAT_RADIUS,
            fg_color=SURFACE_ALT,
            button_color=ACCENT,
            button_hover_color="#D97706",
            dropdown_fg_color="#202020",
            dropdown_hover_color="#2B2B2B",
            dropdown_text_color=TEXT,
            text_color=TEXT,
            dynamic_resizing=False,
            font=ctk.CTkFont(family="Bahnschrift", size=13),
        )
        self.dns_interface_menu.grid(row=7, column=1, sticky="ew", padx=(0, 18), pady=(0, 12))

        apply_dns_button = ctk.CTkButton(
            actions,
            text="Apply DNS Provider",
            height=42,
            corner_radius=FLAT_RADIUS,
            fg_color=PRIMARY_BUTTON,
            hover_color=PRIMARY_BUTTON_HOVER,
            text_color=PRIMARY_TEXT,
            command=self.start_apply_dns,
        )
        apply_dns_button.grid(row=8, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 10))
        self.task_buttons.append(apply_dns_button)

        reset_dns_button = ctk.CTkButton(
            actions,
            text="Restore Automatic DNS",
            height=40,
            corner_radius=FLAT_RADIUS,
            fg_color=SURFACE_ALT,
            hover_color="#343434",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            command=lambda: self.start_apply_dns(force_provider=AUTO_DNS_PROVIDER),
        )
        reset_dns_button.grid(row=9, column=0, sticky="ew", padx=(18, 6), pady=(0, 10))
        self.task_buttons.append(reset_dns_button)

        refresh_adapters_button = ctk.CTkButton(
            actions,
            text="Refresh Adapters",
            height=40,
            corner_radius=FLAT_RADIUS,
            fg_color=SURFACE_ALT,
            hover_color="#343434",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            command=self.refresh_dns_interfaces,
        )
        refresh_adapters_button.grid(row=9, column=1, sticky="ew", padx=(6, 18), pady=(0, 10))

        self.dns_current_label = ctk.CTkLabel(
            actions,
            textvariable=self.dns_current_var,
            justify="left",
            wraplength=430,
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=12),
        )
        self.dns_current_label.grid(row=10, column=0, columnspan=2, sticky="ew", padx=18, pady=(5, 14))

        sequence_frame = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        sequence_frame.grid(row=2, column=1, sticky="nsew", padx=(6, 8), pady=8)
        sequence_frame.grid_columnconfigure(0, weight=1)
        sequence_frame.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            sequence_frame,
            text="Repair Sequence",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 10))

        sequence_box = ctk.CTkTextbox(
            sequence_frame,
            fg_color="#111111",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            corner_radius=FLAT_RADIUS,
            wrap="none",
            font=ctk.CTkFont(family="Cascadia Mono", size=13),
        )
        sequence_box.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        sequence_box.insert("end", "\n".join(" ".join(command) for command in REPAIR_SEQUENCE))
        sequence_box.configure(state="disabled")

        return frame

    def _build_logs_page(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self.page_stack, fg_color=BG, corner_radius=FLAT_RADIUS)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(3, weight=1)

        ctk.CTkLabel(
            frame,
            text="Operational Logs",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=30, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=8, pady=(0, 2))

        ctk.CTkLabel(
            frame,
            text="Manage the report cache, event trail, and shared live-output terminal below.",
            text_color=MUTED,
            font=ctk.CTkFont(family="Bahnschrift", size=14),
        ).grid(row=1, column=0, sticky="w", padx=8, pady=(0, 18))

        controls = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        controls.grid(row=2, column=0, sticky="ew", padx=8, pady=(0, 10))
        controls.grid_columnconfigure((0, 1, 2), weight=1)

        buttons = (
            ("Clear Live Output", self.clear_output),
            ("Copy Report", self.copy_report),
            ("Save Report", self.save_report),
        )
        for column, (label, command) in enumerate(buttons):
            ctk.CTkButton(
                controls,
                text=label,
                height=42,
                corner_radius=FLAT_RADIUS,
                fg_color=SURFACE_ALT,
                hover_color="#343434",
                text_color=TEXT,
                border_width=1,
                border_color=BORDER,
                command=command,
            ).grid(row=0, column=column, sticky="ew", padx=8, pady=16)

        history_shell = ctk.CTkFrame(
            frame,
            fg_color=SURFACE,
            corner_radius=FLAT_RADIUS,
            border_width=1,
            border_color=BORDER,
        )
        history_shell.grid(row=3, column=0, sticky="nsew", padx=8, pady=(0, 8))
        history_shell.grid_columnconfigure(0, weight=1)
        history_shell.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            history_shell,
            text="Event Trail",
            text_color=TEXT,
            font=ctk.CTkFont(family="Bahnschrift", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 10))

        self.event_box = ctk.CTkTextbox(
            history_shell,
            fg_color="#111111",
            text_color=TEXT,
            border_width=1,
            border_color=BORDER,
            corner_radius=FLAT_RADIUS,
            wrap="word",
            font=ctk.CTkFont(family="Cascadia Mono", size=13),
        )
        self.event_box.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 18))
        self.event_box.insert("end", "No events yet.\n")
        self.event_box.configure(state="disabled")

        return frame

    def show_page(self, page_name: str) -> None:
        for name, frame in self.pages.items():
            if name == page_name:
                frame.tkraise()
                self.nav_buttons[name].configure(fg_color=PRIMARY_BUTTON, text_color=PRIMARY_TEXT)
            else:
                self.nav_buttons[name].configure(fg_color="transparent", text_color=TEXT)

    def _on_target_changed(self, *_: Any) -> None:
        target = self.get_target_host()
        self.current_target = target
        self.target_badge.configure(text=f"Target: {target}")
        self.write_active_log()

    def _on_dns_provider_changed(self, *_: Any) -> None:
        profile = DNS_PROVIDERS.get(self.dns_provider_var.get(), DNS_PROVIDERS[DEFAULT_DNS_PROVIDER])
        if profile["mode"] in {"dhcp", "best"}:
            detail = profile["description"]
        else:
            detail = (
                f"{profile['description']}  IPv4: {', '.join(profile['ipv4'])}  "
                f"IPv6: {', '.join(profile['ipv6'])}"
            )
        self.dns_provider_details_var.set(detail)

    def _on_dns_interface_changed(self, *_: Any) -> None:
        self.refresh_dns_preview(announce=False)

    def get_target_host(self) -> str:
        target = self.host_var.get().strip()
        return target or DEFAULT_TARGET

    def _drain_ui_queue(self) -> None:
        try:
            while True:
                callback, args, kwargs = self.ui_queue.get_nowait()
                callback(*args, **kwargs)
        except queue.Empty:
            pass
        finally:
            if not self.stop_event.is_set():
                self.after(100, self._drain_ui_queue)

    def ui_call(self, callback: Any, *args: Any, **kwargs: Any) -> None:
        self.ui_queue.put((callback, args, kwargs))

    def append_output(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {message}\n"
        self.output_history.append(line)
        self.output_box.configure(state="normal")
        self.output_box.insert("end", line)
        self.output_box.see("end")
        self.output_box.configure(state="disabled")
        self.append_history_log("OUTPUT", message)

    def append_event(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        self.event_history.append(line)
        self.last_event = message
        self.event_box.configure(state="normal")
        if len(self.event_history) == 1:
            self.event_box.delete("1.0", "end")
        self.event_box.insert("end", line + "\n")
        self.event_box.see("end")
        self.event_box.configure(state="disabled")
        self.append_history_log("EVENT", message)
        self.write_active_log()

    def set_status(self, message: str) -> None:
        normalized = re.sub(r"\s+", " ", message.strip())
        self.current_status_text = normalized
        self.status_var.set(normalized)
        self.write_active_log()

    def set_summary(self, message: str) -> None:
        self.summary_var.set(message)

    def set_report(self, text: str) -> None:
        self.report_cache = text.strip()
        self.report_box.configure(state="normal")
        self.report_box.delete("1.0", "end")
        self.report_box.insert("end", self.report_cache + "\n")
        self.report_box.see("1.0")
        self.report_box.configure(state="disabled")

    def set_action_buttons_state(self, state: str) -> None:
        for button in self.task_buttons:
            button.configure(state=state)

    def _refresh_admin_state(self) -> None:
        is_admin = self.is_admin()
        text = "Administrator: YES" if is_admin else "Administrator: NO"
        color = GOOD if is_admin else WARN
        self.admin_var.set(text)
        self.admin_badge.configure(fg_color=color, text_color="#101010")
        self.write_active_log()

    def is_admin(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def relaunch_as_admin(self, extra_args: str | list[str] | tuple[str, ...]) -> bool:
        if sys.platform != "win32":
            return False

        extras = [extra_args] if isinstance(extra_args, str) else list(extra_args)
        argv = strip_auto_action_args(sys.argv[1:])
        if getattr(sys, "frozen", False):
            executable = sys.executable
            params = " ".join(quote_windows_arg(arg) for arg in (*argv, *extras))
        else:
            executable = sys.executable
            script = str(Path(sys.argv[0]).resolve())
            params = " ".join(quote_windows_arg(arg) for arg in (script, *argv, *extras))

        result = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            executable,
            params,
            None,
            1,
        )
        return result > 32

    def run_operation(self, title: str, worker: Any, *args: Any) -> None:
        if not self.operation_lock.acquire(blocking=False):
            self.append_output("Another operation is already running. Wait for it to finish.")
            return

        self.busy = True
        self.current_operation = title
        self.current_status_text = title
        self.set_action_buttons_state("disabled")
        self.set_status(title)
        self.append_event(f"{title} started.")
        self.write_active_log()

        thread = threading.Thread(
            target=self._operation_runner,
            args=(title, worker, args),
            daemon=True,
        )
        thread.start()

    def _operation_runner(self, title: str, worker: Any, args: tuple[Any, ...]) -> None:
        try:
            worker(*args)
        except Exception as exc:
            self.current_status_text = f"{title} failed"
            self.ui_call(self.append_output, f"{title} failed: {exc}")
            self.ui_call(self.append_event, f"{title} failed.")
            self.ui_call(self.set_status, f"{title} failed")
        else:
            self.current_status_text = f"{title} complete"
            self.ui_call(self.append_event, f"{title} finished.")
            self.ui_call(self.set_status, f"{title} complete")
        finally:
            self.busy = False
            self.current_operation = ""
            self.write_active_log()
            self.operation_lock.release()
            self.ui_call(self.set_action_buttons_state, "normal")

    def run_command(
        self,
        command: list[str],
        *,
        live_output: bool = True,
        echo_command: bool = True,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        command_text = " ".join(command)
        self.last_command = command_text
        self.append_history_log("COMMAND", command_text)
        self.write_active_log()

        if echo_command:
            self.ui_call(self.append_output, f"> {command_text}")

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )

        try:
            stdout, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, _ = process.communicate()
            stdout = (stdout or "") + "\nCommand timed out."
            self.append_history_log("RESULT", f"{command_text} -> timeout")
            if live_output:
                self.ui_call(self.append_output, "Command timed out.")
            return -1, stdout

        output = (stdout or "").strip()
        self.append_history_log("RESULT", f"{command_text} -> exit {process.returncode}")
        if live_output and output:
            for line in output.splitlines():
                self.ui_call(self.append_output, line)
        return process.returncode, output

    def resolve_system_default(self, host: str) -> list[str]:
        addresses = {
            result[4][0]
            for result in socket.getaddrinfo(host, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
        }
        return sorted(addresses)

    def resolve_with_server(self, host: str, dns_server: str) -> list[str]:
        _, output = self.run_command(
            ["nslookup", host, dns_server],
            live_output=False,
            echo_command=False,
            timeout=10,
        )
        return self.parse_nslookup_addresses(output)

    @staticmethod
    def parse_nslookup_addresses(output: str) -> list[str]:
        addresses: set[str] = set()
        collecting = False

        for raw_line in output.splitlines():
            line = raw_line.strip()
            lower = line.lower()

            if lower.startswith("name:"):
                collecting = True
                continue

            if collecting and (lower.startswith("address:") or lower.startswith("addresses:")):
                _, value = line.split(":", 1)
                for token in re.split(r"[\s,]+", value.strip()):
                    if token:
                        NetMender._add_if_ip(addresses, token)
                continue

            if collecting:
                NetMender._add_if_ip(addresses, line)

        return sorted(addresses)

    @staticmethod
    def _add_if_ip(bucket: set[str], candidate: str) -> None:
        try:
            bucket.add(str(ipaddress.ip_address(candidate.strip())))
        except ValueError:
            return

    @staticmethod
    def parse_ping_latencies(output: str) -> list[float]:
        latencies: list[float] = []
        for line in output.splitlines():
            match = re.search(r"time[=<]\s*(\d+)\s*ms", line, re.IGNORECASE)
            if match:
                latencies.append(float(match.group(1)))
            elif "time<1ms" in line.lower():
                latencies.append(0.5)
        return latencies

    @staticmethod
    def parse_ping_loss(output: str) -> float:
        match = re.search(r"Lost = (\d+).+\((\d+)% loss\)", output, re.IGNORECASE)
        if match:
            return float(match.group(2))
        sent = re.search(r"Sent = (\d+)", output, re.IGNORECASE)
        received = re.search(r"Received = (\d+)", output, re.IGNORECASE)
        if sent and received and int(sent.group(1)) > 0:
            total = int(sent.group(1))
            ok = int(received.group(1))
            return round((1 - (ok / total)) * 100, 1)
        return 100.0

    def update_dashboard_metrics(
        self,
        latency_ms: float | None,
        packet_loss_pct: float | None,
        dns_status: str,
        *,
        jitter_ms: float | None = None,
    ) -> None:
        if latency_ms is None:
            self.latency_card.set_metric("No Reply", 0.0, "Host did not answer", BAD)
        else:
            latency_color = GOOD if latency_ms <= 35 else WARN if latency_ms <= 90 else BAD
            latency_ratio = clamp(1.0 - (latency_ms / 250.0), 0.05, 1.0)
            detail = f"Jitter {jitter_ms:.1f} ms" if jitter_ms is not None else "Healthy RTT sample"
            self.latency_card.set_metric(f"{latency_ms:.1f} ms", latency_ratio, detail, latency_color)

        if packet_loss_pct is None:
            self.loss_card.set_metric("--", 0.0, "No packet-loss sample", BAD)
        else:
            loss_color = GOOD if packet_loss_pct == 0 else WARN if packet_loss_pct <= 2 else BAD
            loss_ratio = clamp(1.0 - (packet_loss_pct / 100.0), 0.0, 1.0)
            detail = "Stable path" if packet_loss_pct == 0 else "Loss detected in probe"
            self.loss_card.set_metric(f"{packet_loss_pct:.1f}%", loss_ratio, detail, loss_color)

        dns_map = {
            "healthy": ("Healthy", 1.0, "Resolvers agree", GOOD),
            "mismatch": ("Mismatch", 0.45, "Resolver discrepancy", WARN),
            "failed": ("Failed", 0.0, "Name resolution failed", BAD),
            "partial": ("Partial", 0.3, "One or more resolvers failed", WARN),
        }
        display, ratio, detail, color = dns_map.get(dns_status, ("Unknown", 0.0, "Awaiting DNS test", MUTED))
        self.dns_card.set_metric(display, ratio, detail, color)

    def clear_output(self) -> None:
        self.output_history.clear()
        self.output_box.configure(state="normal")
        self.output_box.delete("1.0", "end")
        self.output_box.insert("end", "Live output cleared.\n")
        self.output_box.configure(state="disabled")
        self.append_event("Live output cleared.")

    def copy_report(self) -> None:
        if not self.report_cache:
            messagebox.showinfo(APP_NAME, "No report is available to copy yet.")
            return
        self.clipboard_clear()
        self.clipboard_append(self.report_cache)
        self.append_event("Diagnostic report copied to clipboard.")

    def save_report(self) -> None:
        if not self.report_cache:
            messagebox.showinfo(APP_NAME, "No report is available to save yet.")
            return

        filename = filedialog.asksaveasfilename(
            title="Save NetMender Report",
            defaultextension=".txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
            initialfile="NetMender_Report.txt",
        )
        if not filename:
            return

        Path(filename).write_text(self.report_cache + "\n", encoding="utf-8")
        self.append_event(f"Report saved to {filename}.")

    def refresh_dns_interfaces(self, announce: bool = True) -> None:
        thread = threading.Thread(
            target=self._refresh_dns_interfaces_worker,
            args=(announce,),
            daemon=True,
        )
        thread.start()

    def _refresh_dns_interfaces_worker(self, announce: bool) -> None:
        if announce:
            self.ui_call(self.append_output, "Refreshing adapter inventory for DNS controls...")

        _, output = self.run_command(
            ["netsh", "interface", "show", "interface"],
            live_output=False,
            echo_command=False,
            timeout=10,
        )
        interfaces = self.parse_interfaces(output)
        self.ui_call(self._update_dns_interface_menu, interfaces)

    def _update_dns_interface_menu(self, interfaces: list[str]) -> None:
        self.available_dns_interfaces = interfaces
        values = [ALL_CONNECTED_INTERFACES, *interfaces] if interfaces else [ALL_CONNECTED_INTERFACES]
        self.dns_interface_menu.configure(values=values)

        current = self.dns_interface_var.get().strip()
        if current in values:
            self.dns_interface_var.set(current)
        else:
            self.dns_interface_var.set(ALL_CONNECTED_INTERFACES)
        self.refresh_dns_preview(announce=False)

    def refresh_dns_preview(self, announce: bool = False) -> None:
        thread = threading.Thread(
            target=self._refresh_dns_preview_worker,
            args=(announce, None),
            daemon=True,
        )
        thread.start()

    def _refresh_dns_preview_worker(self, announce: bool, interfaces: list[str] | None = None) -> None:
        target_interfaces = interfaces if interfaces is not None else self.available_dns_interfaces
        selection = self.dns_interface_var.get().strip() or ALL_CONNECTED_INTERFACES
        resolved = self.resolve_interface_targets(selection, target_interfaces)

        if not resolved:
            if target_interfaces:
                preview = f"Connected adapters: {', '.join(target_interfaces)}"
            else:
                preview = "No connected adapters detected yet."
            self.ui_call(self.dns_current_var.set, preview)
            return

        if announce:
            self.ui_call(self.append_output, f"Inspecting current DNS settings for {selection}...")

        summaries = self.describe_dns_targets(resolved, emit_to_output=announce)
        preview = "\n".join(summaries)
        self.ui_call(self.dns_current_var.set, preview)

    @staticmethod
    def parse_interfaces(output: str) -> list[str]:
        connected: list[str] = []
        enabled: list[str] = []

        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line or line.lower().startswith("admin state") or line.startswith("-"):
                continue

            parts = re.split(r"\s{2,}", line)
            if len(parts) != 4:
                continue

            admin_state, state, _, name = parts
            if admin_state.lower() != "enabled":
                continue

            enabled.append(name)
            if state.lower() == "connected":
                connected.append(name)

        return connected or enabled

    def resolve_interface_targets(self, selection: str, interfaces: list[str] | None = None) -> list[str]:
        pool = interfaces if interfaces is not None else self.available_dns_interfaces
        if selection == ALL_CONNECTED_INTERFACES:
            return list(pool)
        if selection in pool:
            return [selection]
        return [selection] if selection else []

    @staticmethod
    def extract_ip_addresses(text: str) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()
        for token in re.split(r"[\s,]+", text):
            candidate = token.strip("[]()")
            if not candidate or candidate.lower() == "none":
                continue
            try:
                address = str(ipaddress.ip_address(candidate))
            except ValueError:
                continue
            if address not in seen:
                seen.add(address)
                found.append(address)
        return found

    def query_dns_family(self, family: str, interface_name: str) -> tuple[str, list[str], str]:
        _, output = self.run_command(
            ["netsh", "interface", family, "show", "dnsservers", f"name={interface_name}"],
            live_output=False,
            echo_command=False,
            timeout=10,
        )
        return self.parse_dns_show_output(output)

    def parse_dns_show_output(self, output: str) -> tuple[str, list[str], str]:
        mode = "Unknown"
        addresses: list[str] = []
        seen: set[str] = set()

        for line in output.splitlines():
            lower = line.lower()
            if "configured through dhcp" in lower:
                mode = "DHCP"
            elif "statically configured dns servers" in lower:
                mode = "Static"

            for address in self.extract_ip_addresses(line):
                if address not in seen:
                    seen.add(address)
                    addresses.append(address)

        return mode, addresses, output

    def describe_dns_targets(self, interfaces: list[str], emit_to_output: bool = False) -> list[str]:
        summaries: list[str] = []

        for interface_name in interfaces:
            ipv4_mode, ipv4_addresses, ipv4_output = self.query_dns_family("ipv4", interface_name)
            ipv6_mode, ipv6_addresses, ipv6_output = self.query_dns_family("ipv6", interface_name)

            if emit_to_output:
                self.ui_call(self.append_output, f"DNS configuration for {interface_name}:")
                for line in ipv4_output.splitlines():
                    self.ui_call(self.append_output, line)
                for line in ipv6_output.splitlines():
                    self.ui_call(self.append_output, line)

            ipv4_text = ", ".join(ipv4_addresses) if ipv4_addresses else "None"
            ipv6_text = ", ".join(ipv6_addresses) if ipv6_addresses else "None"
            summaries.append(f"{interface_name}: IPv4 {ipv4_mode} [{ipv4_text}] | IPv6 {ipv6_mode} [{ipv6_text}]")

        return summaries

    def get_dns_benchmark_hosts(self) -> list[str]:
        hosts: list[str] = []
        seen: set[str] = set()

        for host in (self.current_target, DEFAULT_TARGET, "microsoft.com", "cloudflare.com"):
            candidate = host.strip().lower()
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            hosts.append(candidate)

        return hosts

    def benchmark_dns_provider(self, provider_name: str, hosts: list[str]) -> dict[str, Any]:
        profile = DNS_PROVIDERS[provider_name]
        resolver = profile["ipv4"][0]
        latencies_ms: list[float] = []
        successes = 0

        self.ui_call(self.append_output, f"Benchmarking {provider_name} via {resolver}...")
        for host in hosts:
            start = time.perf_counter()
            addresses = self.resolve_with_server(host, resolver)
            elapsed_ms = (time.perf_counter() - start) * 1000
            if addresses:
                successes += 1
                latencies_ms.append(elapsed_ms)
                self.ui_call(
                    self.append_output,
                    f"  {provider_name} resolved {host} in {elapsed_ms:.1f} ms -> {', '.join(addresses)}",
                )
            else:
                self.ui_call(self.append_output, f"  {provider_name} failed to resolve {host}")

        average_ms = statistics.mean(latencies_ms) if latencies_ms else math.inf
        return {
            "provider": provider_name,
            "resolver": resolver,
            "successes": successes,
            "attempts": len(hosts),
            "avg_latency_ms": average_ms,
        }

    def select_best_dns_provider(self) -> tuple[str, list[dict[str, Any]]]:
        hosts = self.get_dns_benchmark_hosts()
        candidates = [name for name, profile in DNS_PROVIDERS.items() if profile["mode"] == "static"]
        results = [self.benchmark_dns_provider(name, hosts) for name in candidates]
        viable = [result for result in results if result["successes"] > 0]

        if not viable:
            raise RuntimeError("Unable to resolve benchmark hosts through any public DNS provider.")

        best = sorted(
            viable,
            key=lambda item: (-item["successes"], item["avg_latency_ms"], item["provider"]),
        )[0]
        return best["provider"], results

    def start_full_diagnostics(self) -> None:
        host = self.get_target_host()
        self.run_operation(f"Full diagnostics for {host}", self.full_diagnostics_worker, host)

    def start_mtu_discovery(self) -> None:
        host = self.get_target_host()
        self.run_operation(f"MTU discovery for {host}", self.single_test_worker, "MTU Discovery", self.mtu_discovery, host)

    def start_stability_test(self) -> None:
        host = self.get_target_host()
        self.run_operation(
            f"Stability stress test for {host}",
            self.single_test_worker,
            "Stability Stress Test",
            self.stability_stress_test,
            host,
        )

    def start_dns_check(self) -> None:
        host = self.get_target_host()
        self.run_operation(f"DNS triple-check for {host}", self.single_test_worker, "DNS Triple-Check", self.dns_triple_check, host)

    def start_tcp_handshake(self) -> None:
        host = self.get_target_host()
        self.run_operation(f"TCP handshake for {host}", self.single_test_worker, "TCP Handshake", self.tcp_handshake, host)

    def start_apply_dns(
        self,
        prompt: bool = True,
        provider_name: str | None = None,
        interface_name: str | None = None,
        force_provider: str | None = None,
    ) -> None:
        if sys.platform != "win32":
            messagebox.showerror(APP_NAME, "DNS configuration is implemented for Windows only.")
            return

        provider = force_provider or provider_name or self.dns_provider_var.get().strip() or DEFAULT_DNS_PROVIDER
        selection = interface_name or self.dns_interface_var.get().strip() or ALL_CONNECTED_INTERFACES
        profile = DNS_PROVIDERS.get(provider)
        if profile is None:
            messagebox.showerror(APP_NAME, f"Unknown DNS provider: {provider}")
            return

        targets = self.resolve_interface_targets(selection)
        if not targets:
            messagebox.showwarning(APP_NAME, "No connected adapter is available for DNS changes. Refresh adapters and try again.")
            return

        if prompt:
            scope = ", ".join(targets)
            if profile["mode"] == "dhcp":
                message = f"Restore automatic DHCP DNS on: {scope}?"
            elif profile["mode"] == "best":
                message = (
                    f"Benchmark Cloudflare, Google Public DNS, Quad9, and OpenDNS on: {scope}?\n\n"
                    "NetMender will apply the fastest successful provider."
                )
            else:
                message = (
                    f"Apply {provider} on: {scope}?\n\n"
                    f"IPv4: {', '.join(profile['ipv4'])}\n"
                    f"IPv6: {', '.join(profile['ipv6'])}"
                )
            if not messagebox.askyesno(APP_NAME, message):
                return

        if not self.is_admin():
            self.append_output("Administrative rights are required to update DNS settings. Requesting UAC elevation...")
            extras = [AUTO_DNS_PROVIDER_FLAG, provider, AUTO_DNS_INTERFACE_FLAG, selection]
            if self.relaunch_as_admin(extras):
                self.append_event("Elevation request submitted for DNS update.")
                self.set_status("Waiting for elevated DNS update")
            else:
                self.append_output("UAC elevation failed or was canceled.")
                self.set_status("Elevation failed")
            return

        if provider in DNS_PROVIDERS:
            self.dns_provider_var.set(provider)
        self.dns_interface_var.set(selection)
        self.show_page("Repair")
        self.run_operation(
            f"DNS update: {provider} on {selection}",
            self.apply_dns_worker,
            provider,
            selection,
            targets,
        )

    def start_deep_repair(self, prompt: bool = True) -> None:
        if sys.platform != "win32":
            messagebox.showerror(APP_NAME, "Deep Repair is implemented for Windows only.")
            return

        if prompt:
            approved = messagebox.askyesno(
                APP_NAME,
                (
                    "Deep Repair will reset Winsock, rebuild the IP stack, flush DNS, "
                    "release/renew the lease, and require a reboot afterward. Continue?"
                ),
            )
            if not approved:
                return

        if not self.is_admin():
            self.append_output("Administrative rights are required. Requesting UAC elevation...")
            if self.relaunch_as_admin([AUTO_REPAIR_FLAG]):
                self.append_event("Elevation request submitted.")
                self.set_status("Waiting for elevated instance")
            else:
                self.append_output("UAC elevation failed or was canceled.")
                self.set_status("Elevation failed")
            return

        self.show_page("Repair")
        self.run_operation("Deep Repair", self.deep_repair_worker)

    def _start_health_monitor(self) -> None:
        thread = threading.Thread(target=self.health_monitor_loop, daemon=True)
        thread.start()

    def health_monitor_loop(self) -> None:
        while not self.stop_event.is_set():
            host = self.current_target
            try:
                dns_status = "failed"
                try:
                    addresses = self.resolve_system_default(host)
                    dns_status = "healthy" if addresses else "failed"
                except Exception:
                    addresses = []

                _, ping_output = self.run_command(
                    ["ping", host, "-n", "4", "-w", "700"],
                    live_output=False,
                    echo_command=False,
                    timeout=10,
                )
                latencies = self.parse_ping_latencies(ping_output)
                packet_loss = self.parse_ping_loss(ping_output)
                latency = statistics.mean(latencies) if latencies else None
                jitter = self.calculate_jitter(latencies) if len(latencies) >= 2 else None

                self.ui_call(self.update_dashboard_metrics, latency, packet_loss, dns_status, jitter_ms=jitter)
                if not addresses and packet_loss >= 100:
                    self.ui_call(self.set_summary, "Telemetry path looks down. Run full diagnostics for root-cause detail.")
            except Exception as exc:
                self.ui_call(self.append_output, f"Health monitor warning: {exc}")

            if self.stop_event.wait(25):
                break

    def single_test_worker(self, test_name: str, test_func: Any, host: str) -> None:
        self.ui_call(self.append_output, f"=== {test_name} :: {host} ===")
        result = test_func(host)
        report = self.render_single_test_report(test_name, host, result)
        self.ui_call(self.set_report, report)
        self.ui_call(self.show_page, "Diagnostics")

    def full_diagnostics_worker(self, host: str) -> None:
        self.ui_call(self.append_output, f"=== Full Diagnostics :: {host} ===")

        mtu = self.mtu_discovery(host)
        stability = self.stability_stress_test(host)
        dns = self.dns_triple_check(host)
        tcp = self.tcp_handshake(host)

        dns_status = "healthy"
        if not dns["system"] and not dns["google"] and not dns["cloudflare"]:
            dns_status = "failed"
        elif dns["discrepancy"]:
            dns_status = "mismatch" if dns["system"] and dns["google"] and dns["cloudflare"] else "partial"

        self.ui_call(
            self.update_dashboard_metrics,
            stability.get("avg_latency_ms"),
            stability.get("packet_loss_pct"),
            dns_status,
            jitter_ms=stability.get("jitter_ms"),
        )

        summary = self.build_root_cause_summary(mtu, stability, dns, tcp)
        report = self.build_full_report(host, summary, mtu, stability, dns, tcp)

        self.ui_call(self.set_summary, summary)
        self.ui_call(self.set_report, report)
        self.ui_call(self.show_page, "Diagnostics")

    def mtu_discovery(self, host: str) -> dict[str, Any]:
        self.ui_call(self.append_output, "Collecting interface MTU data with netsh...")
        _, netsh_output = self.run_command(
            ["netsh", "interface", "ipv4", "show", "subinterfaces"],
            live_output=True,
            echo_command=True,
            timeout=10,
        )

        interface_name = "Unknown"
        interface_mtu = None
        for line in netsh_output.splitlines():
            match = re.match(r"^\s*(\d+)\s+\d+\s+\d+\s+\d+\s+(.+?)\s*$", line)
            if match:
                mtu = int(match.group(1))
                name = match.group(2)
                if mtu < 65535 and "loopback" not in name.lower():
                    interface_mtu = mtu
                    interface_name = name
                    break

        low = 1200
        high = 1472
        best_payload = None
        fragmented = False
        uncertain = False

        while low <= high:
            probe = (low + high) // 2
            self.ui_call(self.append_output, f"MTU probe payload {probe} bytes...")
            _, ping_output = self.run_command(
                ["ping", host, "-n", "1", "-f", "-l", str(probe), "-w", "1200"],
                live_output=False,
                echo_command=False,
                timeout=6,
            )
            lower = ping_output.lower()
            if "reply from" in lower and "ttl=" in lower:
                best_payload = probe
                low = probe + 1
            elif "fragment" in lower:
                fragmented = True
                high = probe - 1
            else:
                uncertain = True
                high = probe - 1

        if best_payload is None:
            return {
                "success": False,
                "interface_name": interface_name,
                "interface_mtu": interface_mtu,
                "path_mtu": None,
                "fragmentation": fragmented,
                "note": "Unable to determine path MTU. ICMP may be filtered or the host may not reply to DF probes.",
            }

        path_mtu = best_payload + PING_HEADER_OVERHEAD
        note = "Fragmentation detected during probing." if fragmented or path_mtu < 1500 else "No fragmentation observed up to Ethernet MTU."
        if uncertain and not fragmented:
            note += " Some probes did not respond cleanly."

        self.ui_call(self.append_output, f"Resolved path MTU: {path_mtu} bytes.")
        return {
            "success": True,
            "interface_name": interface_name,
            "interface_mtu": interface_mtu,
            "path_mtu": path_mtu,
            "fragmentation": fragmented or path_mtu < 1500,
            "note": note,
        }

    def stability_stress_test(self, host: str) -> dict[str, Any]:
        self.ui_call(self.append_output, "Running 50-packet stability stress test...")
        _, ping_output = self.run_command(
            ["ping", host, "-n", "50", "-w", "700"],
            live_output=True,
            echo_command=True,
            timeout=70,
        )

        latencies = self.parse_ping_latencies(ping_output)
        packet_loss = self.parse_ping_loss(ping_output)
        sent = 50
        received = len(latencies)
        avg_latency = statistics.mean(latencies) if latencies else None
        jitter = self.calculate_jitter(latencies) if len(latencies) >= 2 else None

        if avg_latency is not None:
            self.ui_call(
                self.append_output,
                f"Stability result: avg {avg_latency:.1f} ms, jitter {jitter or 0:.1f} ms, loss {packet_loss:.1f}%",
            )
        else:
            self.ui_call(self.append_output, f"Stability result: no latency samples, loss {packet_loss:.1f}%")

        return {
            "success": received > 0,
            "sent": sent,
            "received": received,
            "packet_loss_pct": packet_loss,
            "avg_latency_ms": avg_latency,
            "jitter_ms": jitter,
            "latencies": latencies,
        }

    def dns_triple_check(self, host: str) -> dict[str, Any]:
        self.ui_call(self.append_output, "Resolving host with system DNS...")
        try:
            system_addresses = self.resolve_system_default(host)
        except Exception as exc:
            system_addresses = []
            self.ui_call(self.append_output, f"System DNS lookup failed: {exc}")

        self.ui_call(self.append_output, "Resolving host with Google DNS (8.8.8.8)...")
        try:
            google_addresses = self.resolve_with_server(host, "8.8.8.8")
        except Exception as exc:
            google_addresses = []
            self.ui_call(self.append_output, f"Google DNS lookup failed: {exc}")

        self.ui_call(self.append_output, "Resolving host with Cloudflare DNS (1.1.1.1)...")
        try:
            cloudflare_addresses = self.resolve_with_server(host, "1.1.1.1")
        except Exception as exc:
            cloudflare_addresses = []
            self.ui_call(self.append_output, f"Cloudflare DNS lookup failed: {exc}")

        sets = [set(value) for value in (system_addresses, google_addresses, cloudflare_addresses) if value]
        discrepancy = len(sets) >= 2 and any(candidate != sets[0] for candidate in sets[1:])
        if discrepancy:
            self.ui_call(self.append_output, "DNS discrepancy detected across resolvers.")
        elif sets:
            self.ui_call(self.append_output, "DNS resolvers agree on the returned address set.")
        else:
            self.ui_call(self.append_output, "DNS lookup failed across all tested resolvers.")

        return {
            "system": system_addresses,
            "google": google_addresses,
            "cloudflare": cloudflare_addresses,
            "discrepancy": discrepancy,
        }

    def tcp_handshake(self, host: str) -> dict[str, Any]:
        self.ui_call(self.append_output, "Testing raw TCP handshake to port 443...")
        start = time.perf_counter()

        try:
            with socket.create_connection((host, 443), timeout=5):
                elapsed_ms = (time.perf_counter() - start) * 1000
                self.ui_call(self.append_output, f"TCP 443 handshake succeeded in {elapsed_ms:.1f} ms.")
                return {"success": True, "elapsed_ms": elapsed_ms, "error": None}
        except OSError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000
            self.ui_call(self.append_output, f"TCP 443 handshake failed after {elapsed_ms:.1f} ms: {exc}")
            return {"success": False, "elapsed_ms": elapsed_ms, "error": str(exc)}

    @staticmethod
    def calculate_jitter(latencies: list[float]) -> float | None:
        if len(latencies) < 2:
            return None
        deltas = [abs(current - previous) for previous, current in zip(latencies, latencies[1:])]
        return statistics.mean(deltas) if deltas else None

    def build_root_cause_summary(
        self,
        mtu: dict[str, Any],
        stability: dict[str, Any],
        dns: dict[str, Any],
        tcp: dict[str, Any],
    ) -> str:
        signals: list[str] = []
        packet_loss = stability.get("packet_loss_pct")
        if packet_loss is None:
            packet_loss = 100.0
        jitter = stability.get("jitter_ms")
        avg_latency = stability.get("avg_latency_ms")

        if stability.get("success") and not tcp.get("success"):
            signals.append("Ping replies are present but TCP/443 fails, which points to a firewall, SSL interception, or port-specific block.")

        if mtu.get("fragmentation") and mtu.get("path_mtu"):
            signals.append(
                f"Path MTU is reduced to {mtu['path_mtu']} bytes, which can break large HTTPS downloads if PMTUD is failing."
            )

        if packet_loss >= 3:
            signals.append(f"Packet loss is elevated at {packet_loss:.1f}%, which is high enough to disrupt large downloads.")
        elif jitter is not None and jitter >= 25:
            signals.append(f"Jitter is elevated at {jitter:.1f} ms, indicating an unstable path even if average latency is acceptable.")

        if dns.get("discrepancy"):
            signals.append("System, Google, and Cloudflare resolvers disagree on the destination, suggesting DNS filtering, split-horizon DNS, or hijacking.")

        if not signals and avg_latency is not None and avg_latency > 120:
            signals.append(f"Average latency is high at {avg_latency:.1f} ms, which may degrade session setup for downloads.")

        if not signals:
            return "No decisive transport-layer fault was isolated. The failure may be application-specific, CDN-specific, or caused by endpoint security software."

        return " ".join(signals[:3])

    def build_full_report(
        self,
        host: str,
        summary: str,
        mtu: dict[str, Any],
        stability: dict[str, Any],
        dns: dict[str, Any],
        tcp: dict[str, Any],
    ) -> str:
        mtu_line = "Unavailable"
        if mtu.get("success"):
            mtu_line = (
                f"Interface {mtu.get('interface_name')} local MTU {mtu.get('interface_mtu')}, "
                f"path MTU {mtu.get('path_mtu')} bytes."
            )
        elif mtu.get("note"):
            mtu_line = mtu["note"]

        avg_latency = stability.get("avg_latency_ms")
        jitter = stability.get("jitter_ms")
        stability_line = (
            f"Sent {stability.get('sent', 0)}, received {stability.get('received', 0)}, "
            f"loss {stability.get('packet_loss_pct', 100.0):.1f}%."
        )
        if avg_latency is not None:
            stability_line += f" Average latency {avg_latency:.1f} ms."
        if jitter is not None:
            stability_line += f" Jitter {jitter:.1f} ms."

        tcp_line = "Port 443 reachable." if tcp.get("success") else f"Port 443 failed: {tcp.get('error', 'unknown error')}."

        report_lines = [
            f"{APP_NAME} Diagnostic Report",
            f"Target Host: {host}",
            f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            "",
            "Root Cause Summary",
            summary,
            "",
            "MTU Discovery",
            mtu_line,
            mtu.get("note", ""),
            "",
            "Stability Stress Test",
            stability_line,
            "",
            "DNS Triple-Check",
            f"System Default: {', '.join(dns.get('system') or ['No result'])}",
            f"Google 8.8.8.8: {', '.join(dns.get('google') or ['No result'])}",
            f"Cloudflare 1.1.1.1: {', '.join(dns.get('cloudflare') or ['No result'])}",
            f"Resolver Discrepancy: {'YES' if dns.get('discrepancy') else 'NO'}",
            "",
            "TCP Handshake",
            tcp_line,
        ]
        return "\n".join(line for line in report_lines if line is not None)

    def render_single_test_report(self, test_name: str, host: str, result: dict[str, Any]) -> str:
        if test_name == "MTU Discovery":
            if result.get("success"):
                body = (
                    f"Interface: {result.get('interface_name')}\n"
                    f"Local MTU: {result.get('interface_mtu')}\n"
                    f"Path MTU: {result.get('path_mtu')}\n"
                    f"Fragmentation: {'YES' if result.get('fragmentation') else 'NO'}\n"
                    f"Notes: {result.get('note')}"
                )
            else:
                body = f"MTU detection failed.\nNotes: {result.get('note')}"
        elif test_name == "Stability Stress Test":
            body = (
                f"Sent: {result.get('sent')}\n"
                f"Received: {result.get('received')}\n"
                f"Packet Loss: {result.get('packet_loss_pct', 100.0):.1f}%\n"
                f"Average Latency: {result.get('avg_latency_ms')}\n"
                f"Jitter: {result.get('jitter_ms')}"
            )
        elif test_name == "DNS Triple-Check":
            body = (
                f"System Default: {', '.join(result.get('system') or ['No result'])}\n"
                f"Google 8.8.8.8: {', '.join(result.get('google') or ['No result'])}\n"
                f"Cloudflare 1.1.1.1: {', '.join(result.get('cloudflare') or ['No result'])}\n"
                f"Discrepancy: {'YES' if result.get('discrepancy') else 'NO'}"
            )
        else:
            body = (
                f"Success: {'YES' if result.get('success') else 'NO'}\n"
                f"Elapsed: {result.get('elapsed_ms', math.nan):.1f} ms\n"
                f"Error: {result.get('error') or 'None'}"
            )

        return (
            f"{APP_NAME} :: {test_name}\n"
            f"Target Host: {host}\n"
            f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"{body}\n"
        )

    def run_dns_command(self, command: list[str], *, required: bool) -> bool:
        code, _ = self.run_command(command, live_output=True, echo_command=True, timeout=20)
        if code == 0:
            return True

        self.ui_call(self.append_output, f"DNS command exited with code {code}: {' '.join(command)}")
        if not required:
            self.ui_call(self.append_output, "Continuing because this DNS family update is optional on some adapters.")
        return False

    def apply_dns_family(self, family: str, interface_name: str, profile: dict[str, Any], *, required: bool) -> bool:
        if profile["mode"] == "dhcp":
            return self.run_dns_command(
                ["netsh", "interface", family, "set", "dnsservers", f"name={interface_name}", "source=dhcp"],
                required=required,
            )

        addresses: list[str] = profile[family]
        if not addresses:
            return True

        success = self.run_dns_command(
            [
                "netsh",
                "interface",
                family,
                "set",
                "dnsservers",
                f"name={interface_name}",
                "source=static",
                f"address={addresses[0]}",
                "validate=no",
            ],
            required=required,
        )
        if not success:
            return False

        for index, address in enumerate(addresses[1:], start=2):
            success = self.run_dns_command(
                [
                    "netsh",
                    "interface",
                    family,
                    "add",
                    "dnsservers",
                    f"name={interface_name}",
                    f"address={address}",
                    f"index={index}",
                    "validate=no",
                ],
                required=required,
            )
            if not success and required:
                return False

        return True

    def apply_dns_worker(self, provider_name: str, selection: str, targets: list[str]) -> None:
        requested_provider = provider_name
        profile = DNS_PROVIDERS[requested_provider]
        self.ui_call(self.append_output, f"=== DNS Provider Update :: {requested_provider} ===")
        self.ui_call(self.append_output, f"Target adapters: {', '.join(targets)}")

        if profile["mode"] == "best":
            provider_name, results = self.select_best_dns_provider()
            profile = DNS_PROVIDERS[provider_name]
            self.ui_call(self.dns_provider_var.set, provider_name)
            self.ui_call(self.append_output, f"Best provider selected: {provider_name}")
            for result in results:
                latency_text = "n/a" if math.isinf(result["avg_latency_ms"]) else f"{result['avg_latency_ms']:.1f} ms"
                self.ui_call(
                    self.append_output,
                    f"  {result['provider']}: {result['successes']}/{result['attempts']} successful, avg {latency_text}",
                )

        failures: list[str] = []
        for interface_name in targets:
            self.ui_call(self.append_output, f"Configuring DNS for {interface_name}...")
            ipv4_ok = self.apply_dns_family("ipv4", interface_name, profile, required=True)
            self.apply_dns_family("ipv6", interface_name, profile, required=False)
            if not ipv4_ok:
                failures.append(interface_name)

        self.run_command(["ipconfig", "/flushdns"], live_output=True, echo_command=True, timeout=20)
        summaries = self.describe_dns_targets(targets, emit_to_output=True)
        self.ui_call(self.dns_current_var.set, "\n".join(summaries))

        if failures:
            failure_text = ", ".join(failures)
            if len(failures) == len(targets):
                raise RuntimeError(f"Failed to update IPv4 DNS on: {failure_text}")
            self.ui_call(self.append_output, f"DNS update partially succeeded. IPv4 failed on: {failure_text}")
            self.ui_call(self.set_summary, f"DNS provider {provider_name} applied with warnings. Inspect adapters: {failure_text}.")
        else:
            if profile["mode"] == "dhcp":
                summary = f"Automatic DHCP DNS restored on {selection}."
            elif requested_provider == BEST_DNS_PROVIDER:
                summary = f"Best DNS benchmark selected {provider_name} and applied it on {selection}."
            else:
                summary = f"{provider_name} DNS applied on {selection}. Re-run diagnostics to validate resolver health."
            self.ui_call(self.append_output, "DNS provider update complete.")
            self.ui_call(self.set_summary, summary)

        self.ui_call(self.show_page, "Repair")

    def deep_repair_worker(self) -> None:
        self.ui_call(self.append_output, "=== Deep Repair ===")
        self.ui_call(self.append_output, "Executing elevated network repair sequence.")

        for command in REPAIR_SEQUENCE:
            code, _ = self.run_command(command, live_output=True, echo_command=True, timeout=80)
            if code != 0:
                self.ui_call(self.append_output, f"Command exited with code {code}: {' '.join(command)}")

        self.ui_call(self.append_output, "Deep Repair sequence complete. A reboot is required to finish the Winsock/IP reset cleanly.")
        self.ui_call(self.set_summary, "Deep Repair completed. Reboot the machine before trusting app-level network behavior.")
        self.ui_call(self.show_page, "Repair")
        self.ui_call(self._refresh_admin_state)
        self.ui_call(self.prompt_for_restart)

    def prompt_for_restart(self) -> None:
        approved = messagebox.askyesno(
            APP_NAME,
            (
                "Deep Repair finished, but Winsock and TCP/IP resets do not fully settle until a reboot.\n\n"
                "Restart Windows now?"
            ),
        )
        if not approved:
            self.append_event("Restart deferred after Deep Repair.")
            return

        self.append_event("Restart requested after Deep Repair.")
        self.append_output("Scheduling restart in 10 seconds...")
        self.run_command(
            ["shutdown", "/r", "/t", "10", "/c", "NetMender restart after Deep Repair"],
            live_output=True,
            echo_command=True,
            timeout=10,
        )

    def on_close(self) -> None:
        self.stop_event.set()
        self.busy = False
        self.current_operation = ""
        self.current_status_text = "Closed"
        self.last_event = "Application closed."
        self.append_history_log("SYSTEM", "Application closed.")
        self.write_active_log()
        self.destroy()


def main() -> None:
    autorun_repair = AUTO_REPAIR_FLAG in sys.argv[1:]
    autorun_dns_provider = None
    autorun_dns_interface = None

    args = sys.argv[1:]
    index = 0
    while index < len(args):
        current = args[index]
        if current == AUTO_DNS_PROVIDER_FLAG and index + 1 < len(args):
            autorun_dns_provider = args[index + 1]
            index += 2
            continue
        if current == AUTO_DNS_INTERFACE_FLAG and index + 1 < len(args):
            autorun_dns_interface = args[index + 1]
            index += 2
            continue
        index += 1

    app = NetMender(
        autorun_repair=autorun_repair,
        autorun_dns_provider=autorun_dns_provider,
        autorun_dns_interface=autorun_dns_interface,
    )
    app.mainloop()


if __name__ == "__main__":
    main()
