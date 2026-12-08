import json
import os
import queue
import sqlite3
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import engine as e


class Console:
    def __init__(self, root, state):
        self.root, self.state = root, state
        self.db = e.database(state / "queue.sqlite")
        self.db.execute("UPDATE tasks SET status='待复核',detail='上次处理被中断，请核对成片后重试或重新入队' WHERE status='处理中'")
        self.db.commit()
        self.cfg = e.read_json(state / "settings.json")
        self.rows, self.checked, self.events = {}, set(), queue.Queue()
        self.active = self.running = self.scanning = False
        self.vars = {}
        defaults = dict(root=str(e.DEFAULT_ROOT), app=str(e.DEFAULT_APP),
                        out=str(Path.home()/"Videos"/"剧集交付"), series="", res="", fps="",
                        srt=False, audio=True, timeout="1200")
        for key, value in defaults.items():
            cls = tk.BooleanVar if isinstance(value,bool) else tk.StringVar
            self.vars[key] = cls(value=self.cfg.get(key,value))
        self.search = tk.StringVar()
        self.search.trace_add("write",lambda *_:self.refresh_library())
        self.summary = tk.StringVar(value="选择草稿目录后扫描")
        self.status = tk.StringVar(value="就绪")
        root.title("剪映批量导出控制台")
        root.geometry("1120x720")
        root.minsize(880,560)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI",10), background="#f4f6fa")
        style.configure("Treeview",background="white",fieldbackground="white",rowheight=34)
        style.configure("Treeview.Heading",background="#e5ebf3",padding=6)
        style.configure("Accent.TButton",background="#214bb2",foreground="white",padding=(12,6))
        style.map("Accent.TButton",background=[("active","#163788")])
        base = ttk.Frame(root,padding=18)
        base.pack(fill="both",expand=True)
        top=ttk.Frame(base)
        top.pack(fill="x",pady=(0,12))
        ttk.Label(top,text="剪映批量导出控制台",font=("Microsoft YaHei UI",19,"bold")).pack(side="left")
        self.btn(top,"打开输出目录",self.open_output,"right")
        self.tabs = ttk.Notebook(base)
        self.tabs.pack(fill="both",expand=True)
        lib=self.page("草稿库")
        line=self.bar(lib)
        ttk.Label(line,text="当前剧名").pack(side="left")
        ttk.Entry(line,textvariable=self.vars["series"],width=20).pack(side="left",padx=6)
        ttk.Label(line,text="搜索草稿").pack(side="left")
        ttk.Entry(line,textvariable=self.search,width=22).pack(side="left",padx=6)
        self.btn(line,"扫描草稿",self.scan)
        ttk.Label(lib,textvariable=self.summary).pack(anchor="w",pady=5)
        self.lib=self.table(lib,("选择","集号","草稿名称","交付状态"),(54,66,430,165))
        self.lib.bind("<Button-1>",self.click)
        self.lib.bind("<Double-1>",lambda ev:self.edit_ep() if self.lib.identify_column(ev.x)!="#1" else None)
        actions=self.bar(lib)
        for label,func in [("勾选筛选结果",self.check_visible),("清空勾选",self.clear),("编辑集号",self.edit_ep),("核对集数",self.audit),("仅选有修改",self.changed)]:
            self.btn(actions,label,func)
        self.btn(actions,"加入导出队列",self.enqueue,"right",True)
        jobs=self.page("导出队列")
        tools=self.bar(jobs)
        self.btn(tools,"开始 / 继续",self.start,accent=True)
        self.btn(tools,"本集完成后暂停",self.pause)
        self.btn(tools,"恢复 / 重试选中",self.retry)
        self.btn(tools,"移除选中待办",self.remove)
        self.btn(tools,"交付清单 CSV",self.export_list,"right")
        queue_line=self.bar(jobs)
        self.job_filter=tk.StringVar(value="全部")
        filters=ttk.Combobox(queue_line,textvariable=self.job_filter,state="readonly",width=9,
                             values=("全部","待处理","处理中","已校验","失败","待复核","已跳过"))
        filters.pack(side="left")
        filters.bind("<<ComboboxSelected>>",lambda _:self.refresh_jobs())
        self.job_summary=tk.StringVar()
        ttk.Label(queue_line,textvariable=self.job_summary).pack(side="left",padx=8)
        self.btn(queue_line,"跳过选中待办",self.skip,"right")
        self.jobs=self.table(jobs,("编号","剧名","文件名","状态","说明"),(50,170,160,85,360))
        self.jobs.bind("<Double-1>",self.details)
        self.btn(self.bar(jobs),"导入已有 MP4 校验交付",self.import_video)
        settings=self.page("运行设置")
        for key,label,isfile in [("root","剪映草稿目录",False),("out","交付输出目录",False),("app","剪映启动程序",True)]:
            row=self.bar(settings)
            ttk.Label(row,text=label,width=16).pack(side="left")
            ttk.Entry(row,textvariable=self.vars[key]).pack(side="left",fill="x",expand=True)
            self.btn(row,"浏览",lambda k=key,f=isfile:self.browse(k,f))
        self.presets=self.cfg.get("presets",{})
        self.preset_name=tk.StringVar()
        row=self.bar(settings)
        ttk.Label(row,text="交付预设",width=16).pack(side="left")
        self.preset_box=ttk.Combobox(row,textvariable=self.preset_name,width=18,values=sorted(self.presets))
        self.preset_box.pack(side="left")
        self.btn(row,"应用",self.apply_preset)
        self.btn(row,"保存当前规格",self.save_preset)
        for key,label,items in [("res","分辨率",["","720P","1080P","2K","4K"]),("fps","帧率",["","24fps","25fps","30fps","50fps","60fps"])]:
            row=self.bar(settings)
            ttk.Label(row,text=label,width=16).pack(side="left")
            ttk.Combobox(row,textvariable=self.vars[key],values=items,state="readonly",width=15).pack(side="left")
            ttk.Label(row,text="  留空沿用剪映导出设置").pack(side="left")
        row=self.bar(settings)
        ttk.Label(row,text="单集渲染超时（秒）",width=18).pack(side="left")
        ttk.Entry(row,textvariable=self.vars["timeout"],width=10).pack(side="left")
        for key,label in [("audio","要求成片含音轨"),("srt","从可读草稿的文字轨导出同名 SRT（含标题文字）")]:
            ttk.Checkbutton(settings,text=label,variable=self.vars[key]).pack(anchor="w",pady=4)
        checks=self.bar(settings)
        self.btn(checks,"保存并检测环境",self.diagnose)
        self.btn(checks,"测试剪映首页连接",self.probe)
        ttk.Label(settings,text="自动渲染期间请保持剪映在前台；遇到弹窗时，可暂停并处理后重试。").pack(anchor="w",pady=10)
        ttk.Label(base,textvariable=self.status).pack(anchor="w",pady=(10,0))
        self.refresh_jobs()
        self.root.after(100,self.poll)
        if Path(self.get("root")).is_dir():
            self.root.after(200,self.scan)
        root.protocol("WM_DELETE_WINDOW",self.close)

    def get(self,k): return self.vars[k].get()
    def save(self):
        temp=self.state/"settings.tmp"
        temp.write_text(json.dumps({**{k:v.get() for k,v in self.vars.items()},"presets":self.presets},ensure_ascii=False),encoding="utf-8")
        temp.replace(self.state/"settings.json")

    def apply_preset(self):
        values=self.presets.get(self.preset_name.get().strip())
        if values is None: raise ValueError("请选择已保存的预设")
        for key in ("res","fps","srt","audio"):
            self.vars[key].set(values[key])
        self.status.set("交付规格已应用，新入队任务将使用此预设")

    def save_preset(self):
        name=self.preset_name.get().strip()
        if not name: raise ValueError("请为这组交付规格输入名称")
        self.presets[name]={key:self.get(key) for key in ("res","fps","srt","audio")}
        self.preset_box.configure(values=sorted(self.presets))
        self.save()
        self.status.set("已保存交付预设："+name)

    def page(self,name):
        p=ttk.Frame(self.tabs,padding=10)
        self.tabs.add(p,text=name)
        return p

    def bar(self,parent):
        p=ttk.Frame(parent)
        p.pack(fill="x",pady=4)
        return p

    def btn(self,parent,label,fn,side="left",accent=False):
        def act():
            try: fn()
            except Exception as exc: messagebox.showerror("操作未完成",str(exc),parent=self.root)
        ttk.Button(parent,text=label,command=act,style="Accent.TButton" if accent else "TButton").pack(side=side,padx=2)

    def table(self,parent,columns,widths):
        frame=ttk.Frame(parent)
        frame.pack(fill="both",expand=True)
        tree=ttk.Treeview(frame,columns=columns,show="headings")
        for col,w in zip(columns,widths):
            tree.heading(col,text=col)
            tree.column(col,width=w,minwidth=40,stretch=w>=150)
        scroll=ttk.Scrollbar(frame,command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        tree.pack(fill="both",expand=True)
        return tree

    def browse(self,key,file):
        picked=filedialog.askopenfilename(filetypes=[("剪映","JianyingPro.exe")]) if file else filedialog.askdirectory()
        if picked: self.vars[key].set(picked)

    def scan(self):
        if self.scanning: return
        folder=Path(self.get("root"))
        if not folder.is_dir(): raise ValueError("请在运行设置中选择剪映草稿目录")
        self.save()
        self.scanning=True
        self.summary.set("正在扫描草稿目录…")
        def work():
            try: self.events.put(("scan",e.scan(folder)))
            except Exception as exc: self.events.put(("scan_error",str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def refresh_library(self):
        if not hasattr(self,"lib"): return
        self.lib.delete(*self.lib.get_children())
        successful={}
        for t in self.db.execute("SELECT folder,sig,dest FROM tasks WHERE status='已校验' ORDER BY id"):
            successful[t["folder"]]=t
        self.flags={}
        for path,(_,title,ep,sig) in self.rows.items():
            prev=successful.get(path)
            flag="未导出"
            if prev:
                flag="有修改" if prev["sig"]!=sig else ("已校验" if Path(prev["dest"]).is_file() else "成片缺失")
            self.flags[path]=flag
            if self.search.get().casefold() in title.casefold():
                self.lib.insert("","end",iid=path,values=("☑" if path in self.checked else "□",ep if ep is not None else "—",title,flag))
        self.update_summary()

    def update_summary(self):
        self.summary.set(f"{len(self.rows)} 个草稿   ·   当前显示 {len(self.lib.get_children())}   ·   已勾选 {len(self.checked)}")

    def click(self,ev):
        key=self.lib.identify_row(ev.y)
        if key and self.lib.identify_column(ev.x)=="#1":
            self.checked.symmetric_difference_update([key])
            self.lib.set(key,"选择","☑" if key in self.checked else "□")
            self.update_summary()
            return "break"

    def check_visible(self):
        self.checked.update(self.lib.get_children())
        self.refresh_library()

    def clear(self):
        self.checked.clear()
        self.refresh_library()

    def changed(self):
        self.checked={p for p in self.lib.get_children() if self.flags[p] in ("有修改","成片缺失")}
        self.refresh_library()

    def edit_ep(self):
        if not self.lib.selection(): return
        p=self.lib.selection()[0]
        ep=simpledialog.askinteger("编辑集号",self.rows[p][1],minvalue=0,maxvalue=9999,parent=self.root)
        if ep is not None:
            self.rows[p][2]=ep
            with self.db: self.db.execute("INSERT OR REPLACE INTO mapping VALUES(?,?)",(p,ep))
            self.refresh_library()

    def audit(self):
        ids=self.checked or self.lib.get_children()
        value=simpledialog.askstring("核对集数","本次预计交付的集号范围，例如 47-60",parent=self.root)
        if value is None: return
        import re
        m=re.fullmatch(r"\s*(\d{1,4})\s*[-至–]\s*(\d{1,4})\s*",value)
        if not m or int(m[1])>int(m[2]): raise ValueError("请输入有效范围，例如 47-60")
        from collections import Counter
        counts=Counter(self.rows[p][2] for p in ids)
        expected=set(range(int(m[1]),int(m[2])+1))
        def fmt(nums): return "、".join(map(str,sorted(nums))) or "无"
        messagebox.showinfo("集数核对",f"参与核对 {len(ids)} 条\n缺集：{fmt(expected-counts.keys())}\n重集：{fmt(n for n in counts if n is not None and counts[n]>1)}\n范围外：{fmt(n for n in counts if n is not None and n not in expected)}\n集号待确认：{counts[None]} 条")

    def enqueue(self,imported=""):
        if not self.checked: raise ValueError("先在草稿库勾选草稿")
        if imported and len(self.checked)!=1: raise ValueError("导入成片时请只勾选一个对应草稿")
        opts={k:self.get(k) for k in ("app","audio","srt","res","fps","timeout")}
        opts["timeout"]=int(opts["timeout"])
        if opts["timeout"]<10: raise ValueError("超时至少为 10 秒")
        series=e.component(self.get("series"))
        out=Path(self.get("out"))
        if not out.is_absolute(): raise ValueError("请选择绝对输出路径")
        names=[self.rows[p][1] for p in self.rows]
        added=0
        with self.db:
            for p in sorted(self.checked,key=lambda p:(self.rows[p][2] is None,self.rows[p][2] or 0,p)):
                _,title,ep,sig=self.rows[p]
                if not imported and names.count(title)>1: raise ValueError("草稿库中有同名草稿，无法在剪映首页唯一定位："+title)
                pending=self.db.execute(
                    "SELECT options,dest,ep FROM tasks WHERE folder=? AND sig=? AND series=? "
                    "AND status IN ('待处理','处理中') AND imported=?", (p,sig,series,str(imported)))
                if any(json.loads(row["options"])==opts and row["ep"]==ep and
                       Path(row["dest"]).parent==out/series for row in pending):
                    continue
                e.reserve(self.db,p,sig,title,series,ep,out,opts,imported)
                added+=1
        self.save()
        self.refresh_jobs()
        self.tabs.select(1)
        self.status.set(f"已加入 {added} 个任务，点击「开始 / 继续」运行")

    def import_video(self):
        if len(self.checked)!=1: raise ValueError("先在草稿库勾选对应的一个草稿")
        p=filedialog.askopenfilename(filetypes=[("MP4 成片","*.mp4")])
        if p: self.enqueue(p)

    def refresh_jobs(self):
        sel=self.jobs.selection()
        self.jobs.delete(*self.jobs.get_children())
        counts=dict(self.db.execute("SELECT status,count(*) FROM tasks GROUP BY status"))
        self.job_summary.set("   ".join(f"{key} {counts.get(key,0)}" for key in
                                       ("待处理","处理中","已校验","失败","待复核","已跳过")))
        for t in self.db.execute("SELECT * FROM tasks ORDER BY id"):
            if self.job_filter.get() not in ("全部",t["status"]):
                continue
            self.jobs.insert("","end",iid=str(t["id"]),values=(t["id"],t["series"],Path(t["dest"]).name,t["status"],t["detail"]))
        self.jobs.selection_set([i for i in sel if self.jobs.exists(i)])

    def details(self,ev):
        iid=self.jobs.identify_row(ev.y)
        if not iid: return
        t=self.db.execute("SELECT * FROM tasks WHERE id=?",(iid,)).fetchone()
        messagebox.showinfo("任务详情",f"{t['title']}\n{t['dest']}\n\n{t['status']}\n{t['detail']}")

    def start(self):
        self.running=True
        self.next()

    def pause(self):
        self.running=False
        self.status.set("已请求暂停，当前集完成后停止领取任务" if self.active else "队列已暂停")

    def next(self):
        if self.active or not self.running: return
        t=self.db.execute("SELECT * FROM tasks WHERE status='待处理' ORDER BY id LIMIT 1").fetchone()
        if not t:
            self.running=False
            failed=self.db.execute("SELECT count(*) FROM tasks WHERE status IN ('失败','待复核')").fetchone()[0]
            self.status.set(f"队列已处理完，当前有 {failed} 条需要复核")
            return
        self.active=True
        with self.db: self.db.execute("UPDATE tasks SET status='处理中',detail='' WHERE id=?",(t["id"],))
        self.refresh_jobs()
        self.status.set("正在处理："+t["title"])
        def work():
            try: self.events.put(("done",(t["id"],e.process(t),"")))
            except e.HomeUnavailable as exc: self.events.put(("blocked",(t["id"],None,str(exc))))
            except Exception as exc: self.events.put(("done",(t["id"],None,str(exc))))
        threading.Thread(target=work,daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind,data=self.events.get()
            if kind=="blocked":
                ident,_,error=data
                with self.db:
                    self.db.execute("UPDATE tasks SET status='待处理',detail=? WHERE id=?",(error,ident))
                self.active=self.running=False
                self.refresh_jobs()
                self.status.set("已暂停："+error+"；回到首页后点击「开始 / 继续」")
            elif kind=="probe":
                self.status.set(data)
            elif kind=="done":
                ident,seconds,error=data
                with self.db: self.db.execute("UPDATE tasks SET status=?,seconds=?,detail=? WHERE id=?",("失败" if error else "已校验",seconds,error or "成片解码通过",ident))
                self.active=False
                self.refresh_jobs()
                self.refresh_library()
                if self.running: self.next()
                else: self.status.set("已暂停")
            elif kind=="scan":
                self.scanning=False
                mapped=dict(self.db.execute("SELECT folder,ep FROM mapping"))
                self.rows={r[0]:[r[0],r[1],mapped.get(r[0],r[2]),r[3]] for r in data}
                self.checked.intersection_update(self.rows)
                self.refresh_library()
            else:
                self.scanning=False
                self.summary.set("扫描失败："+data)
        self.root.after(150,self.poll)

    def skip(self):
        with self.db:
            self.db.executemany("UPDATE tasks SET status='已跳过',detail='手动跳过' WHERE id=? AND status='待处理'",
                                [(i,) for i in self.jobs.selection()])
        self.refresh_jobs()

    def retry(self):
        with self.db:
            for i in self.jobs.selection():
                self.db.execute("UPDATE tasks SET status='待处理',detail='' WHERE id=? AND status IN ('失败','待复核','已跳过')",(i,))
        self.refresh_jobs()

    def remove(self):
        with self.db:
            for i in self.jobs.selection():
                self.db.execute("DELETE FROM tasks WHERE id=? AND status='待处理'",(i,))
        self.refresh_jobs()

    def export_list(self):
        ids=self.jobs.selection() or self.jobs.get_children()
        if not ids: raise ValueError("队列为空")
        p=filedialog.asksaveasfilename(defaultextension=".csv",initialfile="剧集交付清单.csv")
        if p: e.manifest(self.db,p,ids)

    def open_output(self):
        path=Path(self.get("out"))
        if not path.is_absolute(): raise ValueError("请选择绝对输出路径")
        path.mkdir(parents=True,exist_ok=True)
        os.startfile(path)

    def probe(self):
        self.status.set("正在检测剪映窗口…")
        def work():
            try: text=e.probe_home()
            except Exception as exc: text="检测失败："+str(exc)
            self.events.put(("probe",text))
        threading.Thread(target=work,daemon=True).start()

    def diagnose(self):
        self.save()
        results=[("草稿目录",Path(self.get("root")).is_dir()),("剪映程序",Path(self.get("app")).is_file())]
        try: binary=e.ffmpeg(self.get("app"))
        except ValueError as ex: binary=str(ex)
        messagebox.showinfo("环境检测","\n".join(f"{s}：{'已找到' if ok else '未找到'}" for s,ok in results)+"\n校验程序："+binary)

    def close(self):
        if self.active:
            self.pause()
            messagebox.showinfo("当前集正在处理","队列已暂停。当前集完成后可关闭窗口。")
            return
        self.save()
        self.db.close()
        self.root.destroy()


if __name__=="__main__":
    import msvcrt
    root=tk.Tk()
    state=Path(os.getenv("LOCALAPPDATA",str(Path.home())))/"JYBatchConsole"
    state.mkdir(parents=True,exist_ok=True)
    lock=(state/"instance.lock").open("a+b")
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:
        root.withdraw()
        messagebox.showinfo("剪映批量导出控制台","控制台已在运行")
    else:
        Console(root,state)
        root.mainloop()

