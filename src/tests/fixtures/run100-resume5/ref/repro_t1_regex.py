import re, os
pat = r"ref/([^\s`\"'\)）】（\]，。；：,\n】]+)"
rx = re.compile(pat)
t = open("/root/one-os/deploys/98/task-853/task-853-maf-sequential-analyst-r2.txt", encoding="utf-8").read()
out = []
for m in rx.finditer(t or ""):
    p = m.group(1).strip().strip("`").strip()
    if not p:
        continue
    if "/" in p or re.search(r"\.\w{2,5}$", p):
        if p not in out:
            out.append(p)
print("cited:", out)
ref = "/root/one-os/deploys/98/task-853/ref"
print("exists:", {p: os.path.exists(os.path.join(ref, p)) for p in out})
print("fabricated:", [p for p in out if not os.path.exists(os.path.join(ref, p))])
# also check r1 and r3 for comparison
for r in ("r1", "r3"):
    t2 = open(f"/root/one-os/deploys/98/task-853/task-853-maf-sequential-analyst-{r}.txt", encoding="utf-8").read()
    out2 = []
    for m in rx.finditer(t2 or ""):
        p = m.group(1).strip().strip("`").strip()
        if not p:
            continue
        if "/" in p or re.search(r"\.\w{2,5}$", p):
            if p not in out2:
                out2.append(p)
    print(r, "cited:", out2, "fabricated:", [p for p in out2 if not os.path.exists(os.path.join(ref, p))])
