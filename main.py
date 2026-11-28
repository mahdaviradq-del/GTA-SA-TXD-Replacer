import threading
import traceback
import sys
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path

from txd_engine import replace_matching_textures, create_txd_from_png, TxdError


def _replace_file_worker(args):
    """CPU-parallel worker for one TXD.

    IMPORTANT: replace_matching_textures itself is unchanged. This worker only
    moves independent TXD jobs into separate processes, so the safe TXD
    structure, Native header, dimensions, format and mip count remain exactly
    under the engine's existing rules.
    """
    txd_path, png_files, output_path, backup = args
    try:
        result = replace_matching_textures(
            Path(txd_path),
            [Path(x) for x in png_files],
            Path(output_path),
            backup_existing=backup,
            generate_mipmaps=True,
            log=None,
        )
        return {"ok": True, "txd": Path(txd_path).name, "result": result}
    except Exception as e:
        return {"ok": False, "txd": Path(txd_path).name, "error": str(e), "traceback": traceback.format_exc()}


def _png_to_txd_worker(args):
    """CPU-parallel worker for one standalone PNG -> TXD job."""
    png, target, fmt, max_size, mips = args
    try:
        result = create_txd_from_png(
            Path(png), Path(target), fmt=fmt, max_size=max_size,
            generate_mipmaps=mips, log=None
        )
        return {"ok": True, "png": Path(png).name, "target": Path(target).name, "result": result}
    except Exception as e:
        return {"ok": False, "png": Path(png).name, "target": Path(target).name, "error": str(e), "traceback": traceback.format_exc()}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("GTA SA TXD Replacer & PNG to TXD")
        self.geometry("980x760")
        self.minsize(820, 680)

        # Use explicit Win32 small/large HICONs instead of relying only on
        # Tk's iconbitmap(). Tk can load an ICO family but may choose a single
        # entry and let Windows scale it, which makes the title-bar icon soft
        # at small/DPI-scaled sizes. We install exact small and large icons
        # with WM_SETICON, while keeping the ICO as the EXE/application icon.
        try:
            base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
            icon_path = base_dir / "icon.ico"
            if icon_path.exists():
                self._set_sharp_win32_icons(str(icon_path))
        except Exception:
            try:
                if icon_path.exists():
                    self.iconbitmap(default=str(icon_path))
            except Exception:
                pass

    def _set_sharp_win32_icons(self, icon_path):
        if sys.platform != "win32":
            self.iconbitmap(default=icon_path)
            return

        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        # LoadImageW with LR_LOADFROMFILE loads the matching image from the
        # multi-resolution ICO. Exact 16/32 px resources are present, so Tk
        # does not have to stretch one large bitmap for the title bar.
        LR_LOADFROMFILE = 0x00000010
        IMAGE_ICON = 1
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        hwnd = self.winfo_id()
        self.update_idletasks()

        load = user32.LoadImageW
        load.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                         ctypes.c_int, ctypes.c_int, wintypes.UINT]
        load.restype = wintypes.HANDLE

        # Pick the exact physical icon size for the current Windows DPI.
        # This avoids Windows scaling a 16/32 px bitmap at 125%, 150%, etc.
        # The ICO contains dedicated entries for the common DPI sizes.
        try:
            dpi = int(user32.GetDpiForWindow(hwnd) or 96)
        except Exception:
            dpi = 96

        available_small = [16, 20, 24, 28, 32, 40, 48, 64]
        available_big = [32, 40, 48, 56, 64, 72, 80, 96]

        def nearest(target, choices):
            return min(choices, key=lambda x: abs(x - target))

        small_px = nearest(round(16 * dpi / 96), available_small)
        big_px = nearest(round(32 * dpi / 96), available_big)

        h_small = load(None, icon_path, IMAGE_ICON, small_px, small_px, LR_LOADFROMFILE)
        h_large = load(None, icon_path, IMAGE_ICON, big_px, big_px, LR_LOADFROMFILE)

        if h_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
        if h_large:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_large)

        # Refresh the exact icon if the window moves between monitors with
        # different DPI settings.
        def refresh_icon(_event=None):
            try:
                dpi2 = int(user32.GetDpiForWindow(hwnd) or 96)
                sp = nearest(round(16 * dpi2 / 96), available_small)
                bp = nearest(round(32 * dpi2 / 96), available_big)
                hs = load(None, icon_path, IMAGE_ICON, sp, sp, LR_LOADFROMFILE)
                hb = load(None, icon_path, IMAGE_ICON, bp, bp, LR_LOADFROMFILE)
                if hs:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hs)
                if hb:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hb)
                self._win32_icon_handles = (hs, hb)
            except Exception:
                pass

        self.bind('<Configure>', refresh_icon, add='+')
        self._win32_icon_handles = (h_small, h_large)

        # Modern dark theme (default)
        self.colors = {
            "bg": "#111318",
            "surface": "#181B22",
            "surface2": "#20242D",
            "input": "#0F1116",
            "border": "#303641",
            "text": "#F3F5F7",
            "muted": "#A9B0BA",
            "accent": "#35B9FF",
            "accent_hover": "#57C6FF",
            "success": "#37D39B",
            "danger": "#FF6678",
        }
        self.action_buttons = []
        self.language = tk.StringVar(value="فارسی")
        self._setup_theme()

        self.png_dir = tk.StringVar()
        self.txd_dir = tk.StringVar()
        self.out_dir = tk.StringVar()
        self.backup = tk.BooleanVar(value=True)

        self.single_png = tk.StringVar()
        self.single_out = tk.StringVar()
        self.single_format = tk.StringVar(value="AUTO")
        self.single_max = tk.StringVar(value="2048")
        self.single_mips = tk.BooleanVar(value=True)

        self.batch_png_files = []
        self.batch_png_count = tk.StringVar(value="0 فایل انتخاب شده")
        self.batch_out = tk.StringVar()
        self.batch_format = tk.StringVar(value="AUTO")
        self.batch_max = tk.StringVar(value="2048")
        self.batch_mips = tk.BooleanVar(value=True)
        self.batch_recursive = tk.BooleanVar(value=False)

        self._build()

    def tr(self, text):
        """Translate interface text while keeping Persian as the default."""
        if self.language.get() != "English":
            return text
        translations = {
            "جایگزینی گروهی": "Batch Replacement", "وضعیت و گزارش عملیات": "Status & Activity Log",
            "حالت امن: رزولوشن، DXT، هدر Native و تعداد Mipmap خود TXD حفظ می‌شود.": "Safe mode: the TXD's resolution, DXT format, Native header, and mipmap count are preserved.",
            "کیفیت DXT1: Encoder باکیفیت‌تر PCA + endpoint refinement.": "DXT1 quality: improved PCA encoder with endpoint refinement.",
            "تبدیل تکی یا گروهی PNGها به TXD؛ می‌توانی چندصد PNG را یکجا انتخاب کنی.": "Convert PNG files to TXD individually or in batches. You can select hundreds of PNGs at once.",
            "هر PNG با همان نام فایل به یک TXD مستقل تبدیل می‌شود؛ مثلاً 200 PNG → 200 TXD.": "Each PNG is converted into a separate TXD with the same filename; for example, 200 PNGs → 200 TXD files.",
            "آماده": "Ready", "پوشه PNG": "PNG Folder", "پوشه TXD": "TXD Folder",
            "پوشه خروجی": "Output Folder", "ساخت نسخه پشتیبان (.bak)": "Create backup files (.bak)",
            "شروع جایگزینی گروهی": "Start Batch Replacement", "تبدیل تکی": "Single Conversion",
            "تبدیل PNG → TXD": "PNG → TXD Conversion", "تبدیل گروهی PNG → TXD": "Batch PNG → TXD",
            "انتخاب چند PNG...": "Select PNG Files...", "انتخاب پوشه PNG...": "Select PNG Folder...",
            "پاک کردن لیست": "Clear List", "زیرپوشه‌ها هم بررسی شوند": "Include Subfolders",
            "فرمت": "Format", "حداکثر رزولوشن": "Maximum Resolution", "Mipmap کامل": "Generate Mipmaps",
            "تبدیل همه PNGهای انتخاب‌شده به TXD": "Convert Selected PNGs to TXD",
            "فایل PNG": "PNG File", "TXD خروجی": "Output TXD", "AUTO: بدون Alpha → DXT1 / دارای Alpha → DXT5": "AUTO: No Alpha → DXT1 / With Alpha → DXT5",
            "ساخت کامل Mipmapها": "Generate Full Mipmaps", "تبدیل PNG به TXD": "Convert PNG to TXD",
            "انتخاب...": "Browse...", "انتخاب PNGها": "Select PNG Files", "انتخاب پوشه PNG": "Select PNG Folder",
            "حداقل یک PNG انتخاب کن.": "Select at least one PNG file.", "پوشه خروجی را انتخاب کن.": "Select an output folder.",
            "شروع پردازش...": "Processing...", "تکمیل شد": "Completed", "خطا": "Error",
            "پوشه‌های نامعتبر": "Invalid Folders", "لطفاً پوشه‌های معتبر PNG و TXD را انتخاب کنید.": "Please select valid PNG and TXD folders.",
            "لطفاً پوشه خروجی را انتخاب کنید.": "Please select an output folder.",
            "هیچ فایل PNG یا TXD پیدا نشد.": "No PNG or TXD files were found.",
            "چیزی برای پردازش وجود ندارد.": "Nothing to process.", "PNG نامعتبر": "Invalid PNG",
            "یک فایل PNG معتبر انتخاب کن.": "Select a valid PNG file.", "در حال ساخت TXD...": "Creating TXD...",
            "ساخت TXD ناموفق بود.": "TXD creation failed.", "موفق": "Succeeded", "خطا": "Errors",
            "Dark Mode • GTA San Andreas": "Dark Mode • GTA San Andreas",
            "جایگزینی گروهی": "Batch Replacement", "Author: @quffe": "Author: @quffe",
        }
        return translations.get(text.strip(), text)

    def change_language(self, _event=None):
        # Rebuild the interface so every visible label updates consistently.
        for child in self.winfo_children():
            child.destroy()
        self.action_buttons = []
        self._build()

    def _setup_theme(self):
        c = self.colors
        self.configure(bg=c["bg"])
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=c["surface"])
        style.configure("Root.TFrame", background=c["bg"])
        style.configure("Surface.TFrame", background=c["surface"])
        style.configure("TLabel", background=c["bg"], foreground=c["text"], font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=c["bg"], foreground=c["muted"], font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=c["bg"], foreground=c["text"], font=("Segoe UI", 20, "bold"))
        style.configure("Subtitle.TLabel", background=c["bg"], foreground=c["muted"], font=("Segoe UI", 10))
        style.configure("TLabelframe", background=c["surface"], foreground=c["text"], bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"], relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background=c["surface"], foreground=c["accent"], font=("Segoe UI", 10, "bold"))
        style.configure("TNotebook", background=c["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", background=c["surface"], foreground=c["muted"], padding=(18, 10), font=("Segoe UI", 10, "bold"), borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", c["accent"]), ("active", c["surface2"])], foreground=[("selected", "#081018"), ("active", c["text"])])
        style.configure("TEntry", fieldbackground=c["input"], foreground=c["text"], insertcolor=c["text"], bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"], padding=7)
        style.configure("TCombobox", fieldbackground=c["input"], background=c["surface2"], foreground=c["text"], arrowcolor=c["accent"], bordercolor=c["border"], padding=6)
        style.map("TCombobox", fieldbackground=[("readonly", c["input"])], foreground=[("readonly", c["text"])])
        style.configure("TCheckbutton", background=c["surface"], foreground=c["text"], font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", c["surface"])], foreground=[("active", c["text"])])
        style.configure("TProgressbar", troughcolor=c["surface2"], background=c["accent"], bordercolor=c["border"], lightcolor=c["accent"], darkcolor=c["accent"], thickness=8)
        style.configure("TScrollbar", background=c["surface2"], troughcolor=c["surface"], arrowcolor=c["muted"], bordercolor=c["surface"])

    def _button(self, parent, text, command, primary=False, compact=False):
        c = self.colors
        bg = c["accent"] if primary else c["surface2"]
        fg = "#071018" if primary else c["text"]
        active = c["accent_hover"] if primary else c["border"]
        b = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                      activebackground=active, activeforeground=fg,
                      relief="flat", bd=0, highlightthickness=0,
                      font=("Segoe UI", 10, "bold" if primary else "normal"),
                      cursor="hand2", padx=14 if not compact else 10, pady=9 if not compact else 6)
        def enter(_):
            if str(b["state"]) != "disabled": b.configure(bg=active)
        def leave(_):
            if str(b["state"]) != "disabled": b.configure(bg=bg)
        b.bind("<Enter>", enter); b.bind("<Leave>", leave)
        self.action_buttons.append(b)
        return b

    def _build(self):
        c = self.colors
        root = ttk.Frame(self, padding=18, style="Root.TFrame")
        root.pack(fill="both", expand=True)

        # Grid is used here instead of an expanding pack chain so the status
        # panel can NEVER be pushed below the visible window.
        root.grid_rowconfigure(1, weight=1)
        root.grid_rowconfigure(3, minsize=190)
        root.grid_columnconfigure(0, weight=1)

        header = ttk.Frame(root)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        title_row = ttk.Frame(header)
        title_row.pack(fill="x")
        ttk.Label(title_row, text="GTA SA TXD Replacer", style="Title.TLabel").pack(side="left", anchor="w")
        language_box = ttk.Combobox(title_row, textvariable=self.language, values=[self.tr("فارسی"), "English"], state="readonly", width=10)
        language_box.pack(side="right")
        language_box.bind("<<ComboboxSelected>>", self.change_language)
        ttk.Label(header, text="Batch texture replacement  •  PNG → TXD  •  Safe DXT workflow", style="Subtitle.TLabel").pack(anchor="w", pady=(3, 0))

        nb = ttk.Notebook(root)
        nb.grid(row=1, column=0, sticky="nsew")

        batch = ttk.Frame(nb, padding=14, style="Surface.TFrame")
        single_page = ttk.Frame(nb, style="Surface.TFrame")
        nb.add(batch, text=self.tr("  جایگزینی گروهی  "))
        nb.add(single_page, text="  PNG → TXD  ")

        self._build_batch(batch)

        # The PNG → TXD page is taller than the available window at smaller
        # sizes. Put its controls inside a real vertical scrolled container so
        # the output-folder and batch-convert controls never disappear below
        # the window. The scrollbar is only needed when the content is taller
        # than the visible page.
        single_canvas = tk.Canvas(single_page, bg=c["surface"], highlightthickness=0, bd=0)
        single_scroll = ttk.Scrollbar(single_page, orient="vertical", command=single_canvas.yview)
        single = ttk.Frame(single_canvas, padding=14, style="Surface.TFrame")
        single_window = single_canvas.create_window((0, 0), window=single, anchor="nw")
        single_canvas.configure(yscrollcommand=single_scroll.set)

        def _single_sync(_event=None):
            single_canvas.configure(scrollregion=single_canvas.bbox("all"))

        def _single_width(event):
            single_canvas.itemconfigure(single_window, width=event.width)

        single.bind("<Configure>", _single_sync)
        single_canvas.bind("<Configure>", _single_width)
        single_canvas.pack(side="left", fill="both", expand=True)
        single_scroll.pack(side="right", fill="y")

        # Mouse wheel scrolling while the pointer is over the PNG → TXD page.
        def _wheel(event):
            single_canvas.yview_scroll(-1 * int(event.delta / 120), "units")

        single_canvas.bind("<Enter>", lambda _e: single_canvas.bind_all("<MouseWheel>", _wheel))
        single_canvas.bind("<Leave>", lambda _e: single_canvas.unbind_all("<MouseWheel>"))
        self._build_single(single)

        footer = ttk.Frame(root)
        footer.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(footer, text="Author: @quffe", style="Muted.TLabel").pack(side="left")
        ttk.Label(footer, text="Dark Mode • GTA San Andreas", style="Muted.TLabel").pack(side="right")

        # Always-visible operation panel: real progress + live log.
        bottom = ttk.LabelFrame(root, text=self.tr("  وضعیت و گزارش عملیات  "), padding=8)
        bottom.grid(row=3, column=0, sticky="nsew", pady=(10, 0))
        bottom.grid_rowconfigure(2, weight=1)
        bottom.grid_columnconfigure(0, weight=1)

        self.progress = ttk.Progressbar(bottom, mode="determinate", maximum=100, value=0)
        self.progress.grid(row=0, column=0, sticky="ew", pady=(0, 5))

        status_row = ttk.Frame(bottom)
        status_row.grid(row=1, column=0, sticky="ew")
        self.status = ttk.Label(status_row, text=self.tr("آماده"))
        self.status.pack(side="left")
        self.progress_text = ttk.Label(status_row, text="0%", style="Muted.TLabel")
        self.progress_text.pack(side="right")

        log_frame = tk.Frame(bottom, bg=c["input"], highlightbackground=c["border"], highlightthickness=1)
        log_frame.grid(row=2, column=0, sticky="nsew", pady=(7, 0))
        self.log = tk.Text(log_frame, wrap="none", state="disabled", height=7,
                           bg=c["input"], fg=c["muted"], insertbackground=c["text"],
                           selectbackground=c["accent"], selectforeground="#071018",
                           relief="flat", bd=0, padx=8, pady=7, font=("Consolas", 9))
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _build_batch(self, parent):
        self._folder_row(parent, self.tr("پوشه PNG"), self.png_dir)
        self._folder_row(parent, self.tr("پوشه TXD"), self.txd_dir)
        self._folder_row(parent, self.tr("پوشه خروجی"), self.out_dir)

        opts = ttk.Frame(parent); opts.pack(fill="x", pady=10)
        ttk.Checkbutton(opts, text=self.tr("ساخت نسخه پشتیبان (.bak)"), variable=self.backup).pack(anchor="w")
        ttk.Label(opts, text=self.tr("حالت امن: رزولوشن، DXT، هدر Native و تعداد Mipmap خود TXD حفظ می‌شود.")).pack(anchor="w", pady=(4, 0))
        ttk.Label(opts, text=self.tr("کیفیت DXT1: Encoder باکیفیت‌تر PCA + endpoint refinement.")).pack(anchor="w")

        self._button(parent, self.tr("شروع جایگزینی گروهی"), self.start_batch, primary=True).pack(fill="x", pady=(10, 0))

    def _build_single(self, parent):
        ttk.Label(parent, text=self.tr("تبدیل PNG → TXD"), font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(0, 8))

        ttk.Label(parent, text=self.tr("تبدیل تکی یا گروهی PNGها به TXD؛ می‌توانی چندصد PNG را یکجا انتخاب کنی.")).pack(anchor="w", pady=(0, 10))

        # Multi-PNG batch selector
        select_box = ttk.LabelFrame(parent, text=self.tr("تبدیل گروهی PNG → TXD"), padding=8)
        select_box.pack(fill="both", expand=True, pady=(0, 10))

        top = ttk.Frame(select_box); top.pack(fill="x")
        self._button(top, self.tr("انتخاب چند PNG..."), self._select_png_files, compact=True).pack(side="left")
        self._button(top, self.tr("انتخاب پوشه PNG..."), self._select_png_folder, compact=True).pack(side="left", padx=6)
        self._button(top, self.tr("پاک کردن لیست"), self._clear_png_list, compact=True).pack(side="left")
        ttk.Checkbutton(top, text=self.tr("زیرپوشه‌ها هم بررسی شوند"), variable=self.batch_recursive).pack(side="right")

        list_frame = ttk.Frame(select_box); list_frame.pack(fill="both", expand=True, pady=(8, 4))
        self.png_list = tk.Listbox(list_frame, height=8, selectmode="extended", font=("Consolas", 9))
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.png_list.yview)
        self.png_list.configure(yscrollcommand=sb.set)
        self.png_list.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        ttk.Label(select_box, textvariable=self.batch_png_count).pack(anchor="w")

        self._folder_row(select_box, self.tr("پوشه خروجی"), self.batch_out)

        opts = ttk.Frame(select_box); opts.pack(fill="x", pady=6)
        ttk.Label(opts, text=self.tr("فرمت"), width=10).pack(side="left")
        ttk.Combobox(opts, textvariable=self.batch_format, values=["AUTO", "DXT1", "DXT3", "DXT5"], state="readonly", width=10).pack(side="left")
        ttk.Label(opts, text=self.tr("حداکثر رزولوشن"), width=14).pack(side="left", padx=(16, 0))
        ttk.Combobox(opts, textvariable=self.batch_max, values=["512", "1024", "2048"], state="readonly", width=10).pack(side="left")
        ttk.Checkbutton(opts, text=self.tr("Mipmap کامل"), variable=self.batch_mips).pack(side="left", padx=16)

        ttk.Label(select_box, text=self.tr("هر PNG با همان نام فایل به یک TXD مستقل تبدیل می‌شود؛ مثلاً 200 PNG → 200 TXD.")).pack(anchor="w", pady=4)
        self._button(select_box, self.tr("تبدیل همه PNGهای انتخاب‌شده به TXD"), self.start_png_batch, primary=True).pack(fill="x", pady=(10, 0))

        # Single file mode
        one = ttk.LabelFrame(parent, text=self.tr("تبدیل تکی"), padding=8)
        one.pack(fill="x", pady=(0, 4))
        self._file_row(one, self.tr("فایل PNG"), self.single_png, save=False, filetypes=[("PNG files", "*.png")])
        self._file_row(one, self.tr("TXD خروجی"), self.single_out, save=True, filetypes=[("TXD files", "*.txd")])
        row = ttk.Frame(one); row.pack(fill="x", pady=4)
        ttk.Label(row, text=self.tr("فرمت"), width=16).pack(side="left")
        ttk.Combobox(row, textvariable=self.single_format, values=["AUTO", "DXT1", "DXT3", "DXT5"], state="readonly", width=12).pack(side="left")
        ttk.Label(row, text=self.tr("AUTO: بدون Alpha → DXT1 / دارای Alpha → DXT5")).pack(side="left", padx=10)
        row = ttk.Frame(one); row.pack(fill="x", pady=4)
        ttk.Label(row, text=self.tr("حداکثر رزولوشن"), width=16).pack(side="left")
        ttk.Combobox(row, textvariable=self.single_max, values=["512", "1024", "2048"], state="readonly", width=12).pack(side="left")
        ttk.Checkbutton(one, text=self.tr("ساخت کامل Mipmapها"), variable=self.single_mips).pack(anchor="w", pady=4)
        self._button(one, self.tr("تبدیل PNG به TXD"), self.start_single, primary=True).pack(fill="x", pady=(8, 0))

    def _folder_row(self, parent, label, variable):
        row = ttk.Frame(parent); row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, width=16).pack(side="left")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
        self._button(row, self.tr("انتخاب..."), lambda v=variable: self._browse_folder(v), compact=True).pack(side="left", padx=(7, 0))

    def _file_row(self, parent, label, variable, save, filetypes):
        row = ttk.Frame(parent); row.pack(fill="x", pady=5)
        ttk.Label(row, text=label, width=16).pack(side="left")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
        self._button(row, self.tr("انتخاب..."), lambda: self._browse_file(variable, save, filetypes), compact=True).pack(side="left", padx=(7, 0))

    def _browse_folder(self, variable):
        p = filedialog.askdirectory()
        if p: variable.set(p)

    def _browse_file(self, variable, save, filetypes):
        if save:
            p = filedialog.asksaveasfilename(defaultextension=".txd", filetypes=filetypes)
        else:
            p = filedialog.askopenfilename(filetypes=filetypes)
        if p: variable.set(p)

    def write_log(self, text): self.after(0, self._write_log, text)
    def _write_log(self, text):
        self.log.configure(state="normal"); self.log.insert("end", text + "\n"); self.log.see("end"); self.log.configure(state="disabled")
    def set_status(self, text):
        self.after(0, lambda: self.status.config(text=str(text)))

    def set_progress(self, value):
        value = max(0.0, min(100.0, float(value)))
        def _set():
            self.progress.config(value=value)
            self.progress_text.config(text=f"{value:.0f}%")
            self.update_idletasks()
        self.after(0, _set)
    def clear_log(self):
        self.log.configure(state="normal"); self.log.delete("1.0", "end"); self.log.configure(state="disabled")

    def _refresh_png_list(self):
        self.png_list.delete(0, "end")
        for p in self.batch_png_files:
            self.png_list.insert("end", str(p))
        self.batch_png_count.set(f"{len(self.batch_png_files)} فایل انتخاب شده")

    def _select_png_files(self):
        paths = filedialog.askopenfilenames(title=self.tr("انتخاب PNGها"), filetypes=[("PNG files", "*.png")])
        if not paths:
            return
        existing = {str(Path(x).resolve()).lower() for x in self.batch_png_files}
        for x in paths:
            p = Path(x)
            if p.is_file() and p.suffix.lower() == ".png" and str(p.resolve()).lower() not in existing:
                self.batch_png_files.append(p)
                existing.add(str(p.resolve()).lower())
        self.batch_png_files.sort(key=lambda x: str(x).lower())
        self._refresh_png_list()

    def _select_png_folder(self):
        folder = filedialog.askdirectory(title=self.tr("انتخاب پوشه PNG"))
        if not folder:
            return
        root = Path(folder)
        iterator = root.rglob("*.png") if self.batch_recursive.get() else root.glob("*.png")
        found = [p for p in iterator if p.is_file()]
        # Also accept .PNG on case-sensitive filesystems.
        if self.batch_recursive.get():
            iterator2 = root.rglob("*.PNG")
        else:
            iterator2 = root.glob("*.PNG")
        found.extend([p for p in iterator2 if p.is_file()])
        existing = {str(x.resolve()).lower() for x in self.batch_png_files}
        for p in found:
            key = str(p.resolve()).lower()
            if key not in existing:
                self.batch_png_files.append(p); existing.add(key)
        self.batch_png_files.sort(key=lambda x: str(x).lower())
        self._refresh_png_list()
        self.write_log(f"{len(found)} PNG از پوشه پیدا شد.")

    def _clear_png_list(self):
        self.batch_png_files.clear()
        self._refresh_png_list()

    def start_png_batch(self):
        files = list(self.batch_png_files)
        if not files:
            messagebox.showwarning(self.tr("PNGها"), self.tr("حداقل یک PNG انتخاب کن.")); return
        out_text = self.batch_out.get().strip()
        if not out_text:
            messagebox.showwarning(self.tr("پوشه خروجی"), self.tr("پوشه خروجی را انتخاب کن.")); return
        out = Path(out_text); out.mkdir(parents=True, exist_ok=True)
        self.clear_log(); self.set_progress(0); self.set_status(self.tr("شروع پردازش...")); self._set_busy(True)
        args = (files, out, self.batch_format.get(), int(self.batch_max.get()), self.batch_mips.get())
        threading.Thread(target=self._png_batch_worker, args=args, daemon=True).start()

    def _png_batch_worker(self, files, out, fmt, max_size, mips):
        success = errors = 0
        try:
            self.write_log(f"تعداد PNG برای تبدیل: {len(files)}")
            self.write_log(f"Format: {fmt} | Max size: {max_size} | Mipmaps: {'ON' if mips else 'OFF'}")

            # Prepare unique output names before starting workers.
            used = {}
            jobs = []
            for png in files:
                stem_key = png.stem.lower()
                count = used.get(stem_key, 0) + 1
                used[stem_key] = count
                out_name = png.stem + (f"_{count}" if count > 1 else "") + ".txd"
                jobs.append((str(png), str(out / out_name), fmt, max_size, mips))

            # PNG->TXD is CPU-heavy. Use separate processes so Python's GIL does
            # not serialize the DXT encoder. The engine itself is unchanged.
            workers = max(1, min(len(jobs), max(1, (os.cpu_count() or 2) - 1)))
            self.write_log(f"پردازش موازی: {workers} هسته/پردازش")
            completed = 0
            with ProcessPoolExecutor(max_workers=workers) as executor:
                future_map = {executor.submit(_png_to_txd_worker, job): job for job in jobs}
                for future in as_completed(future_map):
                    completed += 1
                    job = future_map[future]
                    png_name = Path(job[0]).name
                    try:
                        r = future.result()
                        if r["ok"]:
                            success += 1
                            info = r["result"]
                            self.write_log(f"  [OK] {png_name} -> {r['target']} ({info['width']}x{info['height']}, {info['format']}, {info['levels']} mip)")
                        else:
                            errors += 1
                            self.write_log(f"  [ERROR] {png_name}: {r['error']}")
                    except Exception as e:
                        errors += 1
                        self.write_log(f"  [ERROR] {png_name}: {e}")
                    self.set_status(f"در حال تبدیل {completed}/{len(jobs)}: {png_name}")
                    self.set_progress(completed * 100 / len(jobs))

            self.write_log("")
            self.write_log(self.tr("========== خلاصه تبدیل PNG → TXD =========="))
            self.write_log(f"موفق: {success} | خطا: {errors}")
            self.set_progress(100)
            self.set_status(f"تمام شد. {success} از {len(files)} فایل ساخته شد.")
            self.after(0, lambda: messagebox.showinfo(self.tr("تکمیل شد"), f"تبدیل گروهی تمام شد.\n\nموفق: {success}\nخطا: {errors}\n\nخروجی: {out}"))
        finally:
            self.after(0, lambda: self._set_busy(False))

    def start_batch(self):
        png, txd, out = Path(self.png_dir.get()), Path(self.txd_dir.get()), Path(self.out_dir.get())
        if not png.is_dir() or not txd.is_dir():
            messagebox.showwarning(self.tr("پوشه‌های نامعتبر"), self.tr("لطفاً پوشه‌های معتبر PNG و TXD را انتخاب کنید.")); return
        if not self.out_dir.get():
            messagebox.showwarning(self.tr("پوشه خروجی"), self.tr("لطفاً یک پوشه خروجی انتخاب کنید.")); return
        out.mkdir(parents=True, exist_ok=True); self.clear_log(); self.set_progress(0); self.set_status(self.tr("شروع پردازش...")); self._set_busy(True)
        threading.Thread(target=self._worker, args=(png, txd, out, self.backup.get()), daemon=True).start()

    def _worker(self, png, txd, out, backup):
        try:
            png_files = sorted([p for p in png.iterdir() if p.is_file() and p.suffix.lower() == ".png"])
            txd_files = sorted([p for p in txd.iterdir() if p.is_file() and p.suffix.lower() == ".txd"])
            if not png_files or not txd_files:
                self.write_log(self.tr("هیچ فایل PNG یا TXD پیدا نشد.")); self.set_status(self.tr("چیزی برای پردازش وجود ندارد.")); return
            self.write_log(f"تعداد PNG: {len(png_files)} | تعداد TXD: {len(txd_files)}")
            self.write_log(self.tr("حالت امن: مشخصات Texture مقصد حفظ می‌شود؛ فقط تصویر و mip data جایگزین می‌شود."))
            self.write_log(self.tr("ساختار TXD و الگوریتم امن جایگزینی تغییر نکرده؛ فقط فایل‌های مستقل موازی پردازش می‌شوند."))

            total_replaced = total_missing = total_errors = 0
            total_files = len(txd_files)
            png_args = [str(p) for p in png_files]
            jobs = [(str(t), png_args, str(out / t.name), backup) for t in txd_files]
            workers = max(1, min(len(jobs), max(1, (os.cpu_count() or 2) - 1)))
            self.write_log(f"پردازش موازی: {workers} هسته/پردازش")

            completed = 0
            with ProcessPoolExecutor(max_workers=workers) as executor:
                future_map = {executor.submit(_replace_file_worker, job): job for job in jobs}
                for future in as_completed(future_map):
                    completed += 1
                    txd_path = Path(future_map[future][0])
                    self.set_status(f"در حال پردازش {completed}/{total_files}: {txd_path.name}")
                    try:
                        r = future.result()
                        if r["ok"]:
                            result = r["result"]
                            total_replaced += result["replaced"]
                            total_missing += result["missing"]
                            total_errors += result["errors"]
                            self.write_log(f"\n[FILE {completed}/{total_files}] {txd_path.name}")
                            self.write_log(f"  [OK] replaced={result['replaced']} | missing={result['missing']} | errors={result['errors']}")
                        else:
                            total_errors += 1
                            self.write_log(f"\n[FILE {completed}/{total_files}] {txd_path.name}")
                            self.write_log(f"  [ERROR] {r['error']}")
                    except Exception as e:
                        total_errors += 1
                        self.write_log(f"\n[FILE {completed}/{total_files}] {txd_path.name}")
                        self.write_log(f"  [ERROR] {e}")
                    self.set_progress(completed * 100 / total_files)

            self.write_log(""); self.write_log(self.tr("========== خلاصه =========="))
            self.write_log(f"جایگزین‌شده: {total_replaced} | پیدا نشده: {total_missing} | خطا: {total_errors}")
            self.set_progress(100)
            self.set_status(f"تمام شد. {total_replaced} تکسچر جایگزین شد.")
        finally:
            self.after(0, lambda: self._enable_all())

    def start_single(self):
        png = Path(self.single_png.get())
        if not png.is_file() or png.suffix.lower() != ".png":
            messagebox.showwarning(self.tr("PNG نامعتبر"), self.tr("یک فایل PNG معتبر انتخاب کن.")); return
        out = Path(self.single_out.get()) if self.single_out.get() else png.with_suffix(".txd")
        if out.suffix.lower() != ".txd": out = out.with_suffix(".txd")
        self.single_out.set(str(out)); self.clear_log(); self.set_progress(0); self.set_status(self.tr("شروع پردازش..."))
        self._set_busy(True)
        threading.Thread(target=self._single_worker, args=(png, out, self.single_format.get(), int(self.single_max.get()), self.single_mips.get()), daemon=True).start()

    def _single_worker(self, png, out, fmt, max_size, mips):
        try:
            self.set_status(self.tr("در حال ساخت TXD..."))
            self.write_log(f"PNG: {png.name}")
            self.write_log(f"Format: {fmt} | Max size: {max_size} | Mipmaps: {'ON' if mips else 'OFF'}")
            r = create_txd_from_png(png, out, fmt=fmt, max_size=max_size, generate_mipmaps=mips, log=self.write_log)
            self.set_progress(100); self.set_status(f"TXD ساخته شد: {out.name}")
            messagebox.showinfo(self.tr("تکمیل شد"), f"TXD با موفقیت ساخته شد:\n{out}\n\nTexture: {r['name']}\nSize: {r['width']}×{r['height']}\nFormat: {r['format']}\nMipmaps: {r['levels']}")
        except Exception as e:
            self.write_log(f"[خطا] {e}"); self.write_log(traceback.format_exc()); self.set_status(self.tr("ساخت TXD ناموفق بود."))
            self.after(0, lambda: messagebox.showerror(self.tr("خطا"), str(e)))
        finally:
            self.after(0, lambda: self._set_busy(False))

    def _set_busy(self, busy):
        state = "disabled" if busy else "normal"
        for child in self.winfo_children():
            pass
        # Disable the main action buttons by scanning all descendants.
        for b in self.action_buttons:
            try:
                b.configure(state=state)
            except tk.TclError:
                pass
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, ttk.Button):
                    c.configure(state=state)
                walk(c)
        walk(self)

    def _enable_all(self): self._set_busy(False)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    App().mainloop()
