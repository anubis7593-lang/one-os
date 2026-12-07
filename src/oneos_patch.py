"""Driver-staged safe patch applier (v71).

Why this file exists (run 83, live-page proof): the Codex executor's
only tool is the shell. When the model passes file content as a
double-quoted shell argument (``apply_patch "..."``), bash expands
backticks (command substitution) and ``$`` variables BEFORE the
applier ever sees the patch, so the context lines no longer match the
file — r1: 19 expansion errors, exit 1, "Failed to find expected
lines", target untouched. When it hand-escapes a perl/sed one-liner,
one bad escape breaks the whole command — r3: regex error, exit 255,
target untouched. Both failures are in the model's edit COMMAND, not
in the file, the permissions, or the driver.

Safe path: the model writes the patch to a FILE with a quoted heredoc
(``cat > oneos.patch <<'ONEOS_PATCH'`` — bash performs NO expansion
inside a quoted heredoc, so the bytes reach the file exactly), then
runs ``python3 oneos_patch.py oneos.patch``. This script reads the
patch from the file (never from a shell argument) and applies it with
exact line matching. It validates ALL hunks before writing anything
(no half-applied patch) and prints a machine-readable result the
driver feeds back on failure.

Patch format (the apply_patch format the model already produces):
    *** Begin Patch
    *** Update File: <path relative to the workdir>
    @@
    -old line (must match the file exactly)
    +new line
     context line (must match exactly; a bare empty line counts as an
    empty context line)
    *** End Patch
    *** Add File: <path>  (create; content is the + lines — the bare
    form, no @@ header, is accepted (V76, run 88); the @@ form works
    too, its + lines are the content either way)
    *** Delete File: <path>

Anchor form (v72, run 84): a long single-line function (e.g. app.js
line 14, 1,673 chars) cannot be reproduced verbatim as a `-` line —
the model reconstructs it from memory and diverges (run 84 r3: the
first 46 chars were right, then it dropped `try{` and invented the
rest). For such a line, locate by NUMBER + short anchor instead:
    @@ line 14 anchor async function load(){const ticket=++sequence;
    +<the whole new line>
The anchor is the first ~40 chars of the real line, copied from the
file as read; the helper checks it is a substring of real line N and
replaces that whole line with the + lines. Short lines (<200 chars)
still use the exact -/+ form. Anchor hunks take no `-` or context
lines. All hunks are still validated before anything is written.

Append form (v75, run 87): when the change only ADDS content after
a line — e.g. adding `setInterval(load,30000);` after the last line —
the model must not reproduce that line as a `+` line at all, because
it cannot see it in full (line 140 carries a secret the CLI redacts
in tool output; run 87's model invented the unseen half and deleted
the token-save path). Instead:
    @@ line 140 append
    +setInterval(load,30000);
or, with the anchor as a line-number check:
    @@ line 140 append anchor $('new').onclick=newProject;$('upload').
The + lines are inserted as new lines after line N; line N itself is
untouched. Append hunks take no `-` or context lines either. The
trailing form "@@ line <N> anchor <text> append" is NOT accepted.

Usage: python3 oneos_patch.py <patchfile> [root]
Exit 0 + "PATCH OK: ..." on success; exit 1 + "PATCH FAIL: ..." on
any failure (nothing written). Paths must stay inside root.
"""

import hashlib
import re
import sys
from pathlib import Path

PATCH_BEGIN = "*** Begin Patch"
PATCH_END = "*** End Patch"


class PatchError(Exception):
    """A patch that cannot be applied (bad format, context not found,
    ambiguous match, path escapes the root). Nothing was written."""


def _parse_patch(text):
    """Parse apply_patch-format text into a list of file ops.

    Returns [(op, relpath, hunks)] where op is "update"/"add"/"delete"
    and hunks is a list of [(kind, line)] with kind in ("-", "+", " ").
    Raises PatchError on a malformed patch. Pure, no I/O."""
    lines = (text or "").split("\n")
    # Drop one trailing empty line (the file's final newline).
    if lines and lines[-1] == "":
        lines.pop()
    ops = []
    i = 0
    n = len(lines)
    if n == 0 or lines[0].strip() != PATCH_BEGIN:
        raise PatchError("补丁须以 %s 开头" % PATCH_BEGIN)
    i = 1
    cur = None  # (op, relpath, hunks)
    cur_hunk = None
    while i < n:
        ln = lines[i]
        if ln.strip() == PATCH_END:
            if cur is not None:
                ops.append(cur)
                cur = None
                cur_hunk = None
            i += 1
            continue
        if ln.startswith("*** Update File:"):
            if cur is not None:
                ops.append(cur)
            cur = ("update", ln[len("*** Update File:"):].strip(), [])
            cur_hunk = None
            i += 1
            continue
        if ln.startswith("*** Add File:"):
            if cur is not None:
                ops.append(cur)
            cur = ("add", ln[len("*** Add File:"):].strip(), [])
            cur_hunk = None
            i += 1
            continue
        if ln.startswith("*** Delete File:"):
            if cur is not None:
                ops.append(cur)
            cur = ("delete", ln[len("*** Delete File:"):].strip(), [])
            cur_hunk = None
            i += 1
            continue
        if ln.startswith("@@"):
            if cur is None:
                raise PatchError("第 %d 行：@@ 之前没有 *** Update/Add File 行" % (i + 1))
            # V72: anchor form — "@@ line <N> anchor <text>" locates a
            # long single line by number + short anchor instead of
            # requiring the whole line verbatim as a `-` line (run 84:
            # the model cannot reproduce a 1,673-char minified line).
            # A plain "@@" is the exact-match form (unchanged).
            # V75 (c2): append form — "@@ line <N> append" (bare) or
            # "@@ line <N> append anchor <text>" (anchored). The +
            # lines are inserted as new lines AFTER line N, so the
            # model never has to reproduce a line it cannot see in
            # full (run 87: line 140 carries a secret the CLI redacts
            # in tool output, so its + side was invented). The
            # keyword sits right after the line number, before any
            # anchor, so an anchor that itself contains the word
            # "append" cannot be confused with the keyword. The
            # trailing form "@@ line <N> anchor <text> append" is
            # NOT accepted (it would read as a replace whose anchor
            # ends in " append").
            _anchor = None
            _append = False
            _rest = ln[2:].strip()
            if _rest:
                _m = re.match(r"line\s+(\d+)\s+append\s+anchor\s+(.*)$", _rest)
                if _m:
                    _anchor = (int(_m.group(1)), _m.group(2))
                    _append = True
                else:
                    _m = re.match(r"line\s+(\d+)\s+anchor\s+(.*)$", _rest)
                    if _m:
                        _anchor = (int(_m.group(1)), _m.group(2))
                    else:
                        _m = re.match(r"line\s+(\d+)\s+append$", _rest)
                        if _m:
                            _anchor = (int(_m.group(1)), None)
                            _append = True
                        else:
                            raise PatchError("第 %d 行：@@ 后只允许 'line <行号> anchor <锚文本>' 或 'line <行号> append' 或 'line <行号> append anchor <锚文本>'：%r" % (i + 1, ln[:80]))
            cur_hunk = {"anchor": _anchor, "lines": [], "append": _append,
                        "hunk_index": len(cur[2]) + 1}
            cur[2].append(cur_hunk)
            i += 1
            continue
        if cur is None or cur_hunk is None:
            # V76 (run 88): a bare Add-File block — "*** Add File:
            # <path>" followed directly by + lines, no @@ header —
            # is the form the model naturally writes (it is also what
            # this module's docstring documents: "content is the +
            # lines"), but the parser used to reject the first + line
            # as "outside a hunk" (run 88 r3: PATCH FAIL at line 3,
            # exit 2, no test file, no DESIGN.md — and the && chain
            # stopped, so DESIGN.md never landed either). Accept it:
            # open an implicit hunk for the add op; the add branch
            # below validates the lines (rejects - lines) and writes
            # the file. Update ops still need a @@ header to locate
            # the change — a bare + line under Update File (or with
            # no file op at all) stays an error, now naming the
            # accepted forms.
            if cur is not None and cur[0] == "add":
                cur_hunk = {"anchor": None, "lines": [], "append": False,
                            "hunk_index": len(cur[2]) + 1}
                cur[2].append(cur_hunk)
            else:
                raise PatchError("第 %d 行：补丁行在文件头 / hunk 外：%r"
                                 "（改动现有文件须先写 @@ hunk 头；新建文件用"
                                 " *** Add File: 后直接写 + 行）"
                                 % (i + 1, ln[:80]))
        if cur_hunk["anchor"] is not None and (ln == "" or (ln and ln[0] in ("-", " "))):
            raise PatchError("第 %d 行：锚点 hunk 不能有 - / 空格行：定位靠行号+锚文本，新内容只用 + 行" % (i + 1))
        if ln == "":
            cur_hunk["lines"].append((" ", ""))
        elif ln[0] in ("-", "+", " "):
            cur_hunk["lines"].append((ln[0], ln[1:]))
        else:
            raise PatchError("第 %d 行：hunk 行须以 - / + / 空格开头：%r" % (i + 1, ln[:80]))
        i += 1
    if cur is not None:
        ops.append(cur)
    if not ops:
        raise PatchError("补丁中没有任何 *** Update/Add/Delete File 节")
    return ops


def _resolve(root, relpath):
    """Resolve relpath under root; refuse absolute paths and escapes."""
    root = Path(root).resolve()
    if not relpath or Path(relpath).is_absolute():
        raise PatchError("路径不合法（须为工作目录内相对路径）：%r" % relpath)
    p = (root / relpath).resolve()
    try:
        p.relative_to(root)
    except ValueError:
        raise PatchError("路径逃出工作目录：%r" % relpath)
    return p


def closest_line(file_lines, wanted, min_prefix=20):
    """Return (lineno_1based, line, prefix_len) for the file line sharing
    the longest common prefix with `wanted`, or None when the best
    prefix is shorter than min_prefix. Pure. Used to point a failed
    patch at the real line it tried to touch (run 84: the model's
    `-` line shared only a 46-char prefix with real line 14)."""
    best = None
    for j, ln in enumerate(file_lines):
        k = 0
        _m = min(len(ln), len(wanted))
        while k < _m and ln[k] == wanted[k]:
            k += 1
        if best is None or k > best[2]:
            best = (j + 1, ln, k)
    if best is not None and best[2] >= min_prefix:
        return best
    return None


def _suggested_anchor(line, n=40):
    """The verbatim anchor to hand the model when its anchor is
    rejected (run 86): the first n chars of the real line. A prefix
    is always a substring of the line, so it passes the helper's own
    check, and n=40 is the protocol's target and under the 120-char
    cap — the model can copy it verbatim instead of fabricating one
    (run 86 r2 dropped `try{const o=` from a line it had never been
    shown). Pure."""
    return (line or "")[:n]


def _real_line_excerpt(line, cap=2000):
    """The real line for a helper error, in full when it fits the cap,
    else a 500-char head + a note (V75 (c1), run 87: the helper's
    200-char prefix hid the token-save path on line 140 — the model's
    landed + line matched the real line for exactly 200 chars, then
    invented the rest. The full line shows the structure the model
    must preserve; the token literal itself is still redacted by the
    CLI in tool output, so quoting it here does not leak it to the
    model). Same cap as the V74 feedback picker. Pure."""
    _line = line or ""
    if len(_line) <= cap:
        return _line
    return _line[:500] + "……（该行共 %d 字，仅显示前 500 字）" % len(_line)


def _apply_hunk(file_lines, hunk, relpath, start_at):
    """Apply one hunk to file_lines (list of lines, no trailing \\n).
    hunk is {"anchor": (lineno, text) or None, "lines": [(kind, ln)]}.
    Returns (new_lines, next_pos). Exact hunks search from start_at
    (hunks apply in order); anchor hunks replace whole real line N
    after verifying the anchor is a substring of that line. Raises
    PatchError with the first mismatching line when the hunk's old
    sequence is not found."""
    _anchor = hunk["anchor"]
    _lines = hunk["lines"]
    _append = hunk.get("append", False)
    if _anchor is not None:
        # V72 anchor form (run 84): replace ONE real line, located by
        # number + short anchor text. The line number refers to the
        # file state as hunks apply in order. V75 (c2): append form
        # — when _append, the + lines are inserted as new lines AFTER
        # line N instead of replacing it; the target line itself is
        # untouched. A bare append carries anchor (N, None): no
        # substring check, the line number alone locates it.
        lineno, anchor_text = _anchor
        if anchor_text is not None and not anchor_text:
            raise PatchError("%s：锚文本为空（@@ line <行号> anchor <锚文本>，锚文本为该行开头约 40 字）" % relpath)
        if anchor_text is not None and len(anchor_text) > 120:
            # V74 (run 86): the old message named no line number, so
            # the driver's feedback picker could not tell WHICH line
            # the anchor belonged to and attached the wrong one (r1's
            # anchor failed on line 14; r2's feedback quoted line
            # 140). Name the line and hand over a verbatim anchor the
            # model can copy instead of fabricating one.
            if 1 <= lineno <= len(file_lines):
                raise PatchError("%s：锚文本过长（%d 字，上限 120 字；第 %d 行；用目标行开头约 40 字，建议锚点：%r）"
                                 % (relpath, len(anchor_text), lineno,
                                    _suggested_anchor(file_lines[lineno - 1])))
            raise PatchError("%s：锚文本过长（%d 字，上限 120 字；用目标行开头约 40 字）" % (relpath, len(anchor_text)))
        if not (1 <= lineno <= len(file_lines)):
            raise PatchError("%s：锚点行号 %d 超出文件范围（共 %d 行）" % (relpath, lineno, len(file_lines)))
        new = [ln for kind, ln in _lines if kind == "+"]
        if not new:
            raise PatchError("%s：锚点 hunk 没有 + 行可写入" % relpath)
        if anchor_text is not None and anchor_text not in file_lines[lineno - 1]:
            # V74 (run 86): the old message quoted the real line's
            # first 200 chars but never gave the exact ~40-char
            # anchor — the model had to extract it, the exact
            # operation that failed (r2 dropped `try{const o=`).
            # Append the verbatim suggested anchor. V75 (c1): quote
            # the full real line, not a 200-char prefix — run 87's
            # landed + line matched the real line for exactly 200
            # chars, then invented the rest.
            raise PatchError(
                "%s：第 %d 行不含锚文本 %r；该行内容为：%r；建议锚点：%r"
                % (relpath, lineno, anchor_text[:80],
                   _real_line_excerpt(file_lines[lineno - 1]),
                   _suggested_anchor(file_lines[lineno - 1])))
        if _append:
            return (file_lines[:lineno] + new + file_lines[lineno:],
                    lineno + len(new))
        return (file_lines[:lineno - 1] + new + file_lines[lineno:],
                lineno - 1 + len(new))
    old = [ln for kind, ln in _lines if kind in ("-", " ")]
    new = [ln for kind, ln in _lines if kind in ("+", " ")]
    if not old:
        raise PatchError("%s：hunk 没有旧行/上下文行可定位（只有 + 行无法定位插入位置）" % relpath)
    # Anchor on the first old line, then verify the whole sequence.
    first = old[0]
    candidates = [j for j in range(start_at, len(file_lines))
                  if file_lines[j] == first]
    if not candidates:
        # V72: point at the closest real line so the redo (and the
        # driver feedback) can see what the patch was trying to touch.
        # V75 (c1): quote the full real line, not a 200-char prefix.
        _hint = ""
        _c = closest_line(file_lines, first)
        if _c is not None:
            _hint = "；最接近的是第 %d 行：%r" % (_c[0], _real_line_excerpt(_c[1]))
        raise PatchError(
            "%s：上下文首行在文件中找不到：%r（共 %d 行旧行，第 1 行即不匹配）%s"
            % (relpath, _real_line_excerpt(first), len(old), _hint))
    for j in candidates:
        if file_lines[j:j + len(old)] == old:
            return file_lines[:j] + new + file_lines[j + len(old):], j + len(new)
    # The first line exists but the following lines differ: report how
    # far the best candidate got, so the redo knows what to fix.
    best = 0
    best_j = candidates[0]
    for j in candidates:
        k = 0
        while (k < len(old) and j + k < len(file_lines)
               and file_lines[j + k] == old[k]):
            k += 1
        if k > best:
            best, best_j = k, j
    raise PatchError(
        "%s：上下文不匹配（首行在文件第 %d 行出现，但其后第 %d 行起不同；"
        "旧行第 %d 行不符：%r；文件对应行：%r）"
        % (relpath, best_j + 1, best + 1, best + 1,
           _real_line_excerpt(old[best]) if best < len(old) else "",
           _real_line_excerpt(file_lines[best_j + best])
           if best_j + best < len(file_lines) else ""))


def apply_patch_text(patch_text, root):
    """Apply a patch (text) under root. Validates ALL ops before
    writing ANY file. Returns [(relpath, added, removed, md5)].
    Raises PatchError (nothing written). Pure except for the writes."""
    root = Path(root)
    ops = _parse_patch(patch_text)
    # Validate + compute new contents first (no writes yet).
    planned = []  # (path, new_text_or_None_for_delete, added, removed)
    for op, relpath, hunks in ops:
        p = _resolve(root, relpath)
        if op == "delete":
            if not p.is_file():
                raise PatchError("%s：要删除的文件不存在" % relpath)
            planned.append((p, None, 0, 0))
            continue
        if op == "add":
            if p.exists():
                raise PatchError("%s：要新建的文件已存在（用 Update File 改它）" % relpath)
            new_lines = []
            for hunk in hunks:
                for kind, ln in hunk["lines"]:
                    if kind == "-":
                        raise PatchError("%s：新建文件不能有 - 行" % relpath)
                    new_lines.append(ln)
            planned.append((p, "\n".join(new_lines) + ("\n" if new_lines else ""),
                            len(new_lines), 0))
            continue
        # update
        if not p.is_file():
            raise PatchError("%s：要改的文件不存在" % relpath)
        content = p.read_text(encoding="utf-8", errors="strict")
        file_lines = content.split("\n")
        if file_lines and file_lines[-1] == "":
            file_lines.pop()
        added = removed = 0
        pos = 0
        for _hi, hunk in enumerate(hunks, 1):
            try:
                file_lines, pos = _apply_hunk(file_lines, hunk, relpath, pos)
            except PatchError as e:
                # V75 (run 87): r2's same-round retry fixed the failing
                # anchor but dropped the good hunk — the retry narrowed
                # to the failing hunk and lost the mechanism in the same
                # move (call 2's real-line-based line-14 patch died on
                # the invented line-140 anchor; call 3 re-applied only
                # line 140). The driver cannot see a mid-round retry —
                # the helper's rejection is the only driver voice the
                # model hears inside its own round — so the rejection
                # itself must say: re-submit the WHOLE patch, fixing
                # only the failing hunk. Name the failing hunk
                # (ordinal + total) so the model knows which one it is.
                raise PatchError(
                    "%s；重试时重新提交完整补丁：只修正失败的 hunk"
                    "（第 %d 个 hunk，共 %d 个），其余 hunk 原样照抄，"
                    "不得只提交失败的 hunk。" % (e, _hi, len(hunks)))
            added += sum(1 for kind, _ in hunk["lines"] if kind == "+")
            # An anchor hunk replaces one whole real line: it removes 1
            # line and adds the + lines; an exact hunk removes its - lines.
            # V75 (c2): an append hunk inserts after the line and
            # removes nothing.
            if hunk["anchor"] is not None:
                if not hunk.get("append"):
                    removed += 1
            else:
                removed += sum(1 for kind, _ in hunk["lines"] if kind == "-")
        new_text = "\n".join(file_lines)
        if content.endswith("\n"):
            new_text += "\n"
        planned.append((p, new_text, added, removed))
    # All validated: write.
    results = []
    for p, new_text, added, removed in planned:
        if new_text is None:
            p.unlink()
            results.append((str(p.relative_to(Path(root).resolve())),
                            0, 0, ""))
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new_text, encoding="utf-8")
        md5 = hashlib.md5(new_text.encode("utf-8")).hexdigest()
        results.append((str(p.relative_to(Path(root).resolve())),
                        added, removed, md5))
    return results


def main(argv):
    """CLI: python3 oneos_patch.py <patchfile> [root]."""
    if len(argv) < 2:
        print("用法：python3 oneos_patch.py <补丁文件> [工作目录]")
        return 2
    patch_file = Path(argv[1])
    root = Path(argv[2]) if len(argv) > 2 else Path.cwd()
    try:
        patch_text = patch_file.read_text(encoding="utf-8")
    except Exception as e:
        print("PATCH FAIL：读补丁文件失败：%s" % e)
        return 1
    try:
        results = apply_patch_text(patch_text, root)
    except PatchError as e:
        print("PATCH FAIL：%s" % e)
        return 1
    except Exception as e:
        print("PATCH FAIL：%s：%s" % (type(e).__name__, e))
        return 1
    for relpath, added, removed, md5 in results:
        if md5:
            print("PATCH OK：%s（+%d/-%d 行，md5 %s）" % (relpath, added, removed, md5))
        else:
            print("PATCH OK：%s（已删除）" % relpath)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
