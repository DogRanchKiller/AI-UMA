"""Windows 桌面设置入口。输入仅在本机处理，验证和收盘分析复用命令行流程。"""
import ctypes
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk

from . import ai_relay


def setup(window, config):
    window.title('AI 股市分析 · 中转设置')
    window.resizable(False, False)
    panel = ttk.Frame(window, padding=22)
    panel.pack()
    ttk.Label(panel, text='设置 AI 中转密钥', font=('Microsoft YaHei UI', 14, 'bold')).grid(
        row=0, column=0, columnspan=2, sticky='w')
    ttk.Label(panel, text='{relay}  ·  {requested_group}\n{model}  ·  推理强度 {reasoning_effort}'.format(**config),
              wraplength=420).grid(row=1, column=0, columnspan=2, sticky='w', pady=(8,18))
    ttk.Label(panel, text='API 密钥').grid(row=2, column=0, sticky='w')
    value = tk.StringVar(window)
    entry = ttk.Entry(panel, textvariable=value, width=43, show='●', exportselection=False)
    entry.grid(row=3, column=0, sticky='ew', pady=6, ipady=4)
    status = tk.StringVar(window, '复制密钥后点“粘贴”，或在输入框按 Ctrl+V。')
    ttk.Label(panel, textvariable=status, wraplength=420).grid(row=4, column=0, columnspan=2, sticky='w', pady=(2,15))
    messages = Queue()

    def paste(event=None):
        try:
            text = window.clipboard_get().strip()
        except tk.TclError:
            text = ''
        if text:
            value.set(text)
            entry.focus_set()
        else:
            status.set('剪贴板里没有文字，请先复制密钥。')
        return 'break'

    def changed(*args):
        filled = bool(value.get().strip())
        save.configure(state='normal' if filled else 'disabled')
        status.set('已填入，内容已隐藏。' if filled else '请粘贴或输入密钥。')

    def verify():
        try:
            ai_relay.check_sample()
        except Exception as exc:
            detail = str(exc) if type(exc) is ValueError else '请检查网络和分组。'
            messages.put((True, '密钥已保存，验证未通过。'+detail))
            return
        messages.put((False, '密钥已保存，验证通过。正在分析最近一次收盘数据…'))
        try:
            ai_relay._close()
        except Exception:
            messages.put((True, '密钥已保存，验证通过。收盘分析未完成，请核对收盘数据和服务状态。'))
        else:
            messages.put((True, '密钥已保存，验证通过，收盘分析已生成。可以关闭窗口。'))

    def update_status():
        try:
            done, text = messages.get_nowait()
            status.set(text)
            if done:
                entry.configure(state='normal')
                paste_button.configure(state='normal')
                return
        except Empty:
            pass
        window.after(100, update_status)

    def submit(event=None):
        if save.instate(['disabled']):
            return
        key = value.get().strip()
        if not key.startswith('sk-') or len(key) <= 3:
            status.set('请只粘贴以 sk- 开头的完整密钥，不要带说明文字。')
            return
        try:
            ai_relay._save(key, config)
            if ai_relay._key(config) != key:
                raise ValueError('回读失败')
        except (OSError, ValueError):
            status.set('未能确认保存，请检查密钥格式和本机账户权限。')
            return
        value.set('')
        entry.configure(state='disabled')
        paste_button.configure(state='disabled')
        status.set('密钥已加密保存，正在验证…')
        Thread(target=verify, daemon=True).start()
        window.after(100, update_status)

    paste_button = ttk.Button(panel, text='粘贴', command=paste, width=9)
    paste_button.grid(row=3, column=1, padx=(10,0), ipady=2)
    save = ttk.Button(panel, text='保存并验证', command=submit, state='disabled', default='active')
    save.grid(row=5, column=0, columnspan=2, sticky='e', ipadx=10, ipady=3)
    value.trace_add('write', changed)
    entry.bind('<<Paste>>', paste)
    entry.bind('<Button-3>', paste)
    entry.bind('<Return>', submit)
    window.bind('<Escape>', lambda event: window.destroy())
    window.update_idletasks()
    window.geometry(f'+{(window.winfo_screenwidth()-window.winfo_width())//2}+{(window.winfo_screenheight()-window.winfo_height())//2}')
    entry.focus_set()
    window.lift()


if __name__ == '__main__':
    ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    try:
        setup(root, ai_relay.settings())
    except (OSError, ValueError):
        messagebox.showerror('AI 股市分析', '无法读取中转设置，请检查本机 relay.json。', parent=root)
        root.destroy()
    else:
        root.mainloop()
