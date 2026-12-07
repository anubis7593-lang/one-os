#!/usr/bin/env python3
"""v101 edit script: apply the two driver fixes to
/root/inst-v101/src/dispatch.py (base v100 78f1f187, 11600 lines).

Item 1 (P0, run 100 resume-14 head cause): the r1 analyst concatenated
the Chinese phrase "参考基线路径" into a [算哈希] parameter and the
executor ran it as a real path, returning "文件不存在" -- which the
analyst cited as proof the baseline was missing. Placeholder detection
now covers CJK / space-carrying path specs (path-taking kinds only).

Item 2 (P0, run 100 resume-14 head cause): the fill-in's filled draft
overwrote the instruction-named revision baseline at the workdir root
(dace61a5 -> a481520d). The v100 archive protection only covers the
archive step, not in-round draft writes. Every MAF draft write now
resolves through _maf_draft_write_target: when the target already
exists AND the run instruction names it as a standalone workdir-root
path, the write is redirected into the current round's archive
subdirectory instead of overwriting the baseline.

Each replacement asserts the old text occurs EXACTLY once; the file
is NOT written if any replacement fails. Run on the server:
  /root/one-os/.venv/bin/python /root/inst-v101/v101-edit.py
All old/new strings are raw triple-quoted so backslashes are literal.
"""
import hashlib
import sys

PATH = sys.argv[1] if len(sys.argv) > 1 else "/root/inst-v101/src/dispatch.py"

EDITS = []

# ---- E1: CJK ranges + _maf_contains_cjk (before _maf_is_placeholder_spec) ----
EDITS.append(("E1 CJK ranges + helper",
r'''def _maf_is_placeholder_spec(kind, spec):''',
r'''# v101 item 1 (run 100 resume-14): CJK / fullwidth character ranges
# for the path-phrase test below. A real path in this system is ASCII
# (task-907-..., archive-before-run100/..., ref/..., src/...); a path
# part carrying CJK characters or an internal space is a Chinese
# phrase, not a file path.
_MAF_CJK_RANGES = (
    (0x3400, 0x4DBF),   # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0x3040, 0x309F),   # Hiragana
    (0x30A0, 0x30FF),   # Katakana
    (0xAC00, 0xD7A3),   # Hangul Syllables
    (0xFF00, 0xFFEF),   # Fullwidth forms (incl. ：，。）
    (0x20000, 0x2A6DF), # CJK Unified Ideographs Extension B
)


def _maf_contains_cjk(text):
    """True when text contains any CJK / fullwidth character."""
    for _ch in text or "":
        _o = ord(_ch)
        for _lo, _hi in _MAF_CJK_RANGES:
            if _lo <= _o <= _hi:
                return True
    return False


def _maf_is_placeholder_spec(kind, spec):'''))

# ---- E2: placeholder spec -- CJK / space path parts are placeholders ----
EDITS.append(("E2 placeholder CJK/space path check",
r'''        for _path in _paths:
            if _path in _MAF_READ_PLACEHOLDER_PATH_PARTS:
                return True
            for _part in _path.split("/"):
                _part = _part.strip()
                if _part in _MAF_READ_PLACEHOLDER_PATH_PARTS:
                    return True
                if _part and set(_part) <= {"…", "。", " "}:
                    return True
    return False''',
r'''        for _path in _paths:
            if _path in _MAF_READ_PLACEHOLDER_PATH_PARTS:
                return True
            for _part in _path.split("/"):
                _part = _part.strip()
                if _part in _MAF_READ_PLACEHOLDER_PATH_PARTS:
                    return True
                if _part and set(_part) <= {"…", "。", " "}:
                    return True
            # v101 item 1: a path part carrying CJK characters or an
            # internal space is a Chinese phrase, not a file path
            # (resume-14 r1: "[算哈希:参考基线路径]" was executed as a
            # real path and returned "文件不存在", which the analyst
            # cited as proof the baseline was missing). Real paths
            # here are ASCII, so no real path is lost. Scoped to the
            # path-taking kinds only: a [搜:...] pattern may
            # legitimately be Chinese text.
            if _maf_contains_cjk(_path) or " " in _path:
                return True
    return False'''))

# ---- E3: _maf_draft_write_target helper (before _archive_prev_round_files) ----
EDITS.append(("E3 draft write target helper",
r'''def _archive_prev_round_files(workdir, tid, run_id, protected_text=None):''',
r'''def _maf_draft_write_target(workdir, name, protected_text=None):
    """(path, display_name) for a MAF draft write.

    v101 item 2 (run 100 resume-14, head cause): the fill-in's filled
    draft overwrote the instruction-named revision baseline at the
    workdir root (dace61a5 -> a481520d). The v100 archive protection
    only covers the archive step, not in-round draft writes -- and
    the archive step had deliberately LEFT the baseline at root so
    the analyst could read it, which is exactly where the new round's
    draft then wrote. When the target file already exists AND the
    run instruction names it as a standalone workdir-root path (the
    same test as the archive step, _archive_is_protected), the write
    is redirected into the current round's archive subdirectory
    (archive-before-run<id>/round-<NN>/, the one the archive step
    created at task start), so the baseline survives the round.
    Otherwise the write goes to the workdir root as before.
    display_name is the workdir-relative posix name for the evidence
    (bare name at root, archive-.../round-<NN>/<name> when
    redirected). Never raises: on any surprise it falls back to the
    plain root path (the pre-v101 behaviour).
    """
    try:
        _wd = Path(workdir)
        _target = _wd / name
        if protected_text and _target.exists() and _archive_is_protected(
                protected_text, name):
            # Redirect: the current round's archive subdirectory --
            # the highest round-* under the highest archive-before-run*
            # dir (the archive step creates it at task start; its
            # number is the current round's). Numeric sort, not
            # lexicographic (round-9 < round-10).
            _best = None  # ((run_no, round_no), path)
            for _d in _wd.glob("archive-before-run*/round-*"):
                try:
                    _run_no = int(_d.parent.name.rsplit(
                        "archive-before-run", 1)[1])
                    _round_no = int(_d.name.rsplit("round-", 1)[1])
                except (ValueError, IndexError):
                    continue
                _key = (_run_no, _round_no)
                if _best is None or _key > _best[0]:
                    _best = (_key, _d)
            if _best is not None:
                _dest = _best[1]
            else:
                # No round dir yet (nothing was archived this round,
                # so the archive step created no round-*): use
                # round-01 under the highest archive-before-run* dir.
                _roots = []
                for _r in _wd.glob("archive-before-run*"):
                    if not _r.is_dir():
                        continue
                    try:
                        _roots.append((int(_r.name.rsplit(
                            "archive-before-run", 1)[1]), _r))
                    except (ValueError, IndexError):
                        continue
                if _roots:
                    _dest = max(_roots)[1] / "round-01"
                else:
                    _dest = _wd / "archive-before-run0" / "round-01"
            _dest.mkdir(parents=True, exist_ok=True)
            _target = _dest / name
        try:
            _display = _target.relative_to(_wd).as_posix()
        except ValueError:
            _display = _target.name
        return _target, _display
    except Exception:
        try:
            return Path(workdir) / name, name
        except Exception:
            return Path(name), name


def _archive_prev_round_files(workdir, tid, run_id, protected_text=None):'''))

# ---- E4: fill-in signature gains protected_text ----
EDITS.append(("E4 fill-in signature",
r'''def _maf_fillin_analyst_markers(res, agents, pid, tid, mode, workdir, attempt):''',
r'''def _maf_fillin_analyst_markers(res, agents, pid, tid, mode, workdir, attempt,
                                protected_text=None):'''))

# ---- E5: fill-in unfilled / filled writes go through the helper ----
EDITS.append(("E5 fill-in unfilled/filled writes",
r'''        try:
            (Path(workdir) / _unfilled_name).write_text(_draft, encoding="utf-8")
        except Exception:
            _unfilled_name = ""
        try:
            (Path(workdir) / _filled_name).write_text(_ftext, encoding="utf-8")
        except Exception:
            _filled_name = ""''',
r'''        # v101 item 2: resolve the draft write target first --
        # when the name is an instruction-named baseline that already
        # exists at the workdir root, the write is redirected into
        # the current round's archive subdirectory instead of
        # overwriting the baseline (resume-14 r1: the filled draft
        # overwrote dace61a5 -> a481520d).
        _unfilled_path, _unfilled_name = _maf_draft_write_target(
            workdir, _unfilled_name, protected_text)
        try:
            _unfilled_path.write_text(_draft, encoding="utf-8")
        except Exception:
            _unfilled_name = ""
        _filled_path, _filled_name = _maf_draft_write_target(
            workdir, _filled_name, protected_text)
        try:
            _filled_path.write_text(_ftext, encoding="utf-8")
        except Exception:
            _filled_name = ""'''))

# ---- E6: fill-in reviewer stale / re-review writes go through the helper ----
EDITS.append(("E6 fill-in reviewer writes",
r'''                _stale_name = ("task-%d-maf-%s-reviewer-unfilled-r%d.txt"
                               % (tid, mode, attempt))
                _rereview_name = ("task-%d-maf-%s-reviewer-fillin-r%d.txt"
                                  % (tid, mode, attempt))
                try:
                    (Path(workdir) / _stale_name).write_text(
                        _rev_o.get("text") or "", encoding="utf-8")
                except Exception:
                    _stale_name = ""
                try:
                    (Path(workdir) / _rereview_name).write_text(_rrtext, encoding="utf-8")
                except Exception:
                    _rereview_name = ""''',
r'''                _stale_name = ("task-%d-maf-%s-reviewer-unfilled-r%d.txt"
                               % (tid, mode, attempt))
                _rereview_name = ("task-%d-maf-%s-reviewer-fillin-r%d.txt"
                                  % (tid, mode, attempt))
                # v101 item 2: same baseline protection as the draft
                # writes above (a reviewer file can also be an
                # instruction-named baseline).
                _stale_path, _stale_name = _maf_draft_write_target(
                    workdir, _stale_name, protected_text)
                try:
                    _stale_path.write_text(
                        _rev_o.get("text") or "", encoding="utf-8")
                except Exception:
                    _stale_name = ""
                _rereview_path, _rereview_name = _maf_draft_write_target(
                    workdir, _rereview_name, protected_text)
                try:
                    _rereview_path.write_text(_rrtext, encoding="utf-8")
                except Exception:
                    _rereview_name = ""'''))

# ---- E7: fill-in appendix rewrite uses the SAME resolved filled path ----
EDITS.append(("E7 fill-in appendix rewrite",
r'''                try:
                    (Path(workdir) / _filled_name).write_text(_ftext, encoding="utf-8")
                except Exception:
                    pass''',
r'''                try:
                    # v101 item 2: rewrite the SAME resolved target
                    # as the filled write above (not the bare root
                    # name) -- otherwise the appendix rewrite would
                    # overwrite the baseline the filled write just
                    # avoided.
                    _filled_path.write_text(_ftext, encoding="utf-8")
                except Exception:
                    pass'''))

# ---- E8: fill-in call site passes the instruction as protected_text ----
EDITS.append(("E8 fill-in call site",
r'''    _fillin, _fillin_note, _fillin_used = _maf_fillin_analyst_markers(
        res, agents, pid, tid, mode, workdir, attempt)''',
r'''    # v101 item 2: the run instruction (ctx) is the protected
    # text, the same text the archive step uses -- files it names as
    # standalone workdir-root paths are the baselines a draft write
    # must not overwrite.
    _fillin, _fillin_note, _fillin_used = _maf_fillin_analyst_markers(
        res, agents, pid, tid, mode, workdir, attempt, protected_text=ctx)'''))

# ---- E9: continuation file write goes through the helper ----
EDITS.append(("E9 continuation file write",
r'''        _cont_name = "task-%d-maf-%s-%s-r%d-continuation.txt" % (tid, mode, _tan, attempt)
        try:
            (workdir / _cont_name).write_text(
                "续写记录（第 %d 轮）：%s 的输出在 completion %d 处截断（原稿 %d 字），续写 %d 字、%d Token。\n"
                "续写文本只补全被截断的输出；本轮工作流内的复核意见针对的是截断前版本，续写部分未经本轮复核。\n\n%s"
                % (attempt, _tan, _tct, len(_ttxt), len(_cont_text), _cont_used or 0, _cont_text),
                encoding="utf-8")
        except Exception:
            _cont_name = ""''',
r'''        _cont_name = "task-%d-maf-%s-%s-r%d-continuation.txt" % (tid, mode, _tan, attempt)
        # v101 item 2: same baseline protection as the fill-in
        # drafts (a continuation file can also be instruction-named).
        _cont_path, _cont_name = _maf_draft_write_target(workdir, _cont_name, ctx)
        try:
            _cont_path.write_text(
                "续写记录（第 %d 轮）：%s 的输出在 completion %d 处截断（原稿 %d 字），续写 %d 字、%d Token。\n"
                "续写文本只补全被截断的输出；本轮工作流内的复核意见针对的是截断前版本，续写部分未经本轮复核。\n\n%s"
                % (attempt, _tan, _tct, len(_ttxt), len(_cont_text), _cont_used or 0, _cont_text),
                encoding="utf-8")
        except Exception:
            _cont_name = ""'''))

# ---- E10: continuation reviewer stale / re-review writes go through the helper ----
EDITS.append(("E10 continuation reviewer writes",
r'''                _stale_name = ("task-%d-maf-%s-reviewer-truncated-r%d.txt"
                               % (tid, mode, attempt))
                _rereview_name = ("task-%d-maf-%s-reviewer-rereview-r%d.txt"
                                  % (tid, mode, attempt))
                try:
                    (workdir / _stale_name).write_text(
                        _rev_o.get("text") or "", encoding="utf-8")
                except Exception:
                    _stale_name = ""
                try:
                    (workdir / _rereview_name).write_text(_rtext, encoding="utf-8")
                except Exception:
                    _rereview_name = ""''',
r'''                _stale_name = ("task-%d-maf-%s-reviewer-truncated-r%d.txt"
                               % (tid, mode, attempt))
                _rereview_name = ("task-%d-maf-%s-reviewer-rereview-r%d.txt"
                                  % (tid, mode, attempt))
                # v101 item 2: same baseline protection as the draft
                # writes (a reviewer file can also be an
                # instruction-named baseline).
                _stale_path, _stale_name = _maf_draft_write_target(
                    workdir, _stale_name, ctx)
                try:
                    _stale_path.write_text(
                        _rev_o.get("text") or "", encoding="utf-8")
                except Exception:
                    _stale_name = ""
                _rereview_path, _rereview_name = _maf_draft_write_target(
                    workdir, _rereview_name, ctx)
                try:
                    _rereview_path.write_text(_rtext, encoding="utf-8")
                except Exception:
                    _rereview_name = ""'''))

# ---- E11: per-agent file write + legacy copy go through the helper ----
EDITS.append(("E11 per-agent file write",
r'''        fpath = workdir / ("task-%d-maf-%s-%s-r%d.txt" % (tid, mode, an, attempt))
        fpath.write_text(text, encoding="utf-8")
        try:
            (workdir / ("task-%d-maf-%s-%s.txt" % (tid, mode, an))).write_bytes(fpath.read_bytes())
        except Exception:
            pass
        files.append(fpath.name)''',
r'''        # v101 item 2: the per-agent file carries the same filled
        # draft text as the fill-in file, so it gets the same
        # baseline protection (a future instruction may name it).
        _fname = "task-%d-maf-%s-%s-r%d.txt" % (tid, mode, an, attempt)
        fpath, _fname = _maf_draft_write_target(workdir, _fname, ctx)
        fpath.write_text(text, encoding="utf-8")
        _legacy_name = "task-%d-maf-%s-%s.txt" % (tid, mode, an)
        _lpath, _legacy_name = _maf_draft_write_target(workdir, _legacy_name, ctx)
        try:
            _lpath.write_bytes(fpath.read_bytes())
        except Exception:
            pass
        files.append(_fname)'''))

# ---- E12: aggregated file write + legacy copy go through the helper ----
EDITS.append(("E12 aggregated file write",
r'''    if agg_texts:
        agg_path = workdir / ("task-%d-maf-%s-aggregated-r%d.txt" % (tid, mode, attempt))
        agg_path.write_text("\n\n--- 聚合输出（多 agent 合并，未署名到单一 agent） ---\n\n".join(agg_texts),
                            encoding="utf-8")
        try:
            (workdir / ("task-%d-maf-%s-aggregated.txt" % (tid, mode))).write_bytes(agg_path.read_bytes())
        except Exception:
            pass
        files.append(agg_path.name)''',
r'''    if agg_texts:
        # v101 item 2: same baseline protection as the per-agent
        # files (an aggregated draft can also be instruction-named).
        _agg_name = "task-%d-maf-%s-aggregated-r%d.txt" % (tid, mode, attempt)
        agg_path, _agg_name = _maf_draft_write_target(workdir, _agg_name, ctx)
        agg_path.write_text("\n\n--- 聚合输出（多 agent 合并，未署名到单一 agent） ---\n\n".join(agg_texts),
                            encoding="utf-8")
        _agg_legacy = "task-%d-maf-%s-aggregated.txt" % (tid, mode)
        _alpath, _agg_legacy = _maf_draft_write_target(workdir, _agg_legacy, ctx)
        try:
            _alpath.write_bytes(agg_path.read_bytes())
        except Exception:
            pass
        files.append(_agg_name)'''))


def main():
    with open(PATH, encoding="utf-8") as f:
        src = f.read()
    for name, old, new in EDITS:
        n = src.count(old)
        if n != 1:
            print("FAIL %s: old text occurs %d times (want 1)" % (name, n))
            sys.exit(1)
        src = src.replace(old, new)
        print("ok %s" % name)
    with open(PATH, "w", encoding="utf-8") as f:
        f.write(src)
    print("wrote %s md5=%s lines=%d" % (
        PATH, hashlib.md5(src.encode("utf-8")).hexdigest(), src.count("\n") + 1))


if __name__ == "__main__":
    main()
