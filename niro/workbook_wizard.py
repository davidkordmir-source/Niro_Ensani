"""Tkinter connection wizard. The main application applies the user's file choice."""

from base64 import b64encode
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from arabic_reshaper import reshape
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont


COPY = {
    "title": ("اتصال بانک پرسنل", "Connect your workbook"),
    "lead": ("فایل اکسل را از همین رایانه انتخاب کنید یا یک بانک تازه بسازید.",
             "Choose an Excel file from this computer or start with a blank workbook."),
    "lead_open": ("فایل اکسل را از همین رایانه انتخاب کنید.", "Choose an Excel file from this computer."),
    "open": ("انتخاب فایل اکسل", "Choose Excel file"),
    "create": ("ساخت بانک تازه", "Create blank workbook"),
    "offline": ("ذخیره و همگام‌سازی محلی", "Local storage and sync"),
    "idle": ("مسیر فایل انتخاب‌شده اینجا نمایش داده می‌شود.", "The selected file will appear here."),
    "apply": ("تأیید و ادامه", "Confirm and continue"),
    "cancel": ("انصراف", "Cancel"),
    "excel": ("فایل اکسل", "Excel workbook"),
}

_ASSETS = Path(__file__).parent / "assets"


class WorkbookWizard:
    def __init__(self, request):
        self.fa = request.get("language") == "fa"
        self.t = lambda key: COPY[key][not self.fa]
        self.request = request
        self.selected = None
        self.result = {}
        self.captions = []
        self.root = tk.Tk()
        root = self.root
        root.title(self.t("title"))
        root.configure(bg="#111d30")
        root.minsize(540, 323)
        root.geometry("612x376")
        root.protocol("WM_DELETE_WINDOW", root.destroy)
        root.bind("<Escape>", lambda _: root.destroy())
        root.bind("<Return>", lambda _: self.confirm())
        self._icon()

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Desk.TButton", padding=(14, 10), background="#20334d", foreground="#e9f1fd",
                        bordercolor="#385575", lightcolor="#20334d", darkcolor="#20334d")
        style.map("Desk.TButton", background=[("active", "#304d6d")])
        style.configure("Apply.TButton", padding=(18, 10), background="#75e4d1", foreground="#102839",
                        bordercolor="#75e4d1", lightcolor="#75e4d1", darkcolor="#75e4d1")
        style.map("Apply.TButton", background=[("disabled", "#29384e"), ("active", "#a3f1df")],
                  foreground=[("disabled", "#9cadc2")])

        side = "right" if self.fa else "left"
        anchor = "e" if self.fa else "w"
        body = tk.Frame(root, background="#111d30", padx=26, pady=23)
        body.pack(fill="both", expand=True)
        ribbon = self._label(body, self.t("offline"), "#8ce5d8", 13, True)
        ribbon.pack(anchor=anchor)
        headline = self._label(body, self.t("title"), "#f5f8ff", 31, True)
        headline.pack(anchor=anchor, pady=(6, 1))
        lead = self._label(body, self.t("lead" if request.get("allow_create") else "lead_open"), "#bdd0e6", 14)
        lead.pack(anchor=anchor, pady=(0, 14))

        pick = tk.Frame(body, background="#111d30")
        pick.pack(fill="x")
        open_button = self._button(pick, "open", lambda: self.pick("open"))
        open_button.pack(side=side, padx=(3, 3))
        if request.get("allow_create"):
            create = self._button(pick, "create", lambda: self.pick("create"))
            create.pack(side=side, padx=3)
            if request.get("mode") == "create":
                create.focus_set()
        self.path_image = self._image(self.t("idle"), "#bdcde1", 14)
        self.path = tk.Label(body, text=self.t("idle"), image=self.path_image, background="#192940",
                             padx=12, pady=12, anchor=anchor)
        self.path.pack(fill="x", pady=(14, 12))
        footer = tk.Frame(body, background="#111d30")
        footer.pack(fill="x", side="bottom")
        self.apply = self._button(footer, "apply", self.confirm, primary=True)
        self.apply.state(["disabled"])
        self.apply.pack(side=side, padx=3)
        self._button(footer, "cancel", root.destroy).pack(side=side, padx=3)

    def _icon(self):
        if sys.platform == "win32":
            self.root.iconbitmap(default=str(_ASSETS / "niro.ico"))
        else:
            self.icon = tk.PhotoImage(file=str(_ASSETS / "niro.png")).subsample(5)
            self.root.iconphoto(True, self.icon)

    def _image(self, text, color, size, bold=False, path=False):
        if path:
            text = text[-128:].translate({ord(mark): None for mark in "\u2066\u2067\u2068\u2069\n\r"})
        text = get_display(reshape(text), base_dir="L" if path or not self.fa else "R")
        face = "Vazirmatn-Bold.ttf" if bold else "Vazirmatn-Regular.ttf"
        font = ImageFont.truetype(str(_ASSETS / "fonts" / face), size, layout_engine=ImageFont.Layout.BASIC)
        if path:
            while len(text) > 1 and font.getlength(text) > 460:
                text = "…" + text[2:]
        left, top, right, bottom = font.getbbox(text)
        image = Image.new("RGBA", (max(1, right - left), max(1, bottom - top)))
        ImageDraw.Draw(image).text((-left, -top), text, font=font, fill=color)
        buffer = BytesIO()
        image.save(buffer, "PNG")
        return tk.PhotoImage(master=self.root, data=b64encode(buffer.getvalue()), format="png")

    def _label(self, parent, text, color, size, bold=False):
        caption = self._image(text, color, size, bold)
        self.captions.append(caption)
        return tk.Label(parent, text=text, image=caption, background="#111d30")

    def _button(self, parent, key, command, *, primary=False):
        text = self.t(key)
        caption = self._image(text, "#102839" if primary else "#e9f1fd", 14, primary)
        self.captions.append(caption)
        artwork = caption
        if primary:
            disabled = self._image(text, "#9cadc2", 14, True)
            self.captions.append(disabled)
            artwork = (caption, "disabled", disabled)
        return ttk.Button(parent, text=text, image=artwork, style="Apply.TButton" if primary else "Desk.TButton",
                          command=command)

    def pick(self, mode):
        choices = {"parent": self.root, "title": self.t(mode), "filetypes": [(self.t("excel"), "*.xlsx")]}
        if folder := self.request.get("directory"):
            choices["initialdir"] = folder
        if mode == "open":
            selection = filedialog.askopenfilename(**choices)
        else:
            selection = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile="Personnel.xlsx", **choices)
        if selection:
            self.selected = {"mode": mode, "path": selection}
            self.path_image = self._image(selection, "#e0edfc", 14, path=True)
            self.path.configure(text=selection, image=self.path_image)
            self.apply.state(["!disabled"])
            self.apply.focus_set()

    def confirm(self):
        if self.selected:
            self.result = self.selected
            self.root.destroy()


def main():
    testing = "--self-test" in sys.argv
    support = Path(sys.executable).parent / "tcl"
    if (support / "tcl8.6" / "init.tcl").is_file():
        os.environ["TCL_LIBRARY"] = str(support / "tcl8.6")
        os.environ["TK_LIBRARY"] = str(support / "tk8.6")
    request = {"language": "fa", "allow_create": True} if testing else json.loads(sys.stdin.buffer.read())
    wizard = WorkbookWizard(request)
    if testing:
        assert wizard.apply.instate(["disabled"])
        wizard.root.after(50, wizard.root.destroy)
    wizard.root.mainloop()
    print(json.dumps(wizard.result))


if __name__ == "__main__":
    main()
