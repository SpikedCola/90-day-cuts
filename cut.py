#!/usr/bin/env python3
"""Cut episodes into one file per storyline (couple), from a cut list."""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor

FORMAT = 1
TAG = "CUT_SEGMENTS"          # file tag holding the segments a clip was cut from
SEASON_TAG = "CUT_SEASON"     # season-file tag: every episode's segments for that couple
EXT = ".mp4"
MP4_FLAGS = ["-movflags", "+use_metadata_tags+faststart"]   # keep our custom tags in the MP4
EXTRAS = "EXTRAS"
VIDEO_EXT = (".mkv", ".mp4")


# ---------------------------------------------------------------- cut list
def parse_ts(v):
    """'1:02:03.456', '02:03.4', '123.4' or 123.4 -> seconds."""
    if isinstance(v, (int, float)): return float(v)
    s = str(v).strip(); sec = 0.0
    for part in s.split(":"): sec = sec * 60 + float(part)
    return sec


def fmt_ts(x):
    ms = int(round(x * 1000)); h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}"


def load_cuts(path):
    """Load and validate a cuts.json. Returns (doc, errors, warnings)."""
    err, warn = [], []
    try:
        doc = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, [f"{path}: {e}"], []
    if doc.get("format") != FORMAT:
        err.append(f"format is {doc.get('format')!r}, this cut.py understands {FORMAT}")
    couples = doc.get("couples") or {}
    for c in couples:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", c) or c == EXTRAS:
            err.append(f"couple key {c!r} must be letters/digits/_/- and not {EXTRAS}")
    for ep, e in (doc.get("episodes") or {}).items():
        if not re.fullmatch(r"S\d\dE\d\d", ep):
            err.append(f"{ep}: episode key must look like S03E01"); continue
        dur = (e.get("source") or {}).get("duration")
        prev_end, n_couple = None, 0
        for i, c in enumerate(e.get("cuts") or []):
            where = f"{ep} cut {i + 1} ({c.get('label')}, {c.get('start')})"
            try:
                s, t = parse_ts(c["start"]), parse_ts(c["end"])
            except (KeyError, ValueError):
                err.append(f"{where}: bad start/end"); continue
            lab = c.get("label", "")
            if t <= s: err.append(f"{where}: end is not after start")
            if prev_end is not None and s < prev_end - 0.0005: err.append(f"{where}: overlaps the previous cut")
            if prev_end is not None and s > prev_end + 0.0005:
                warn.append(f"{where}: gap of {s - prev_end:.3f}s before it (that footage is left out)")
            if dur and t > dur + 0.1: err.append(f"{where}: ends after the episode ({fmt_ts(dur)})")
            if lab in couples: n_couple += 1
            elif "_and_" in lab or not re.fullmatch(r"[A-Z][A-Z0-9_]*", lab):
                err.append(f"{where}: label {lab!r} is not a couple listed in 'couples' (typo?)")
            prev_end = t
        if not n_couple: err.append(f"{ep}: no couple cuts")
    return doc, err, warn


def plan_episode(ep, e, couples, extras=True):
    """-> ordered {output label: [(start, end), ...]} for one episode."""
    groups = {}
    for c in e["cuts"]:
        lab = c["label"] if c["label"] in couples else EXTRAS
        if lab == EXTRAS and not extras: continue
        groups.setdefault(lab, []).append((parse_ts(c["start"]), parse_ts(c["end"])))
    return groups


def seg_sig(items):
    return ",".join(f"{s:.3f}-{e:.3f}" for s, e in items)


# ---------------------------------------------------------------- media helpers
def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def ffprobe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags:stream=index,codec_type,codec_name",
             "-of", "json", path])
    if r.returncode != 0: return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def media_duration(info):
    try:
        return float(info["format"]["duration"])
    except (TypeError, KeyError, ValueError):
        return None


def clip_tag(info, tag=TAG):
    tags = ((info or {}).get("format") or {}).get("tags") or {}
    for k, v in tags.items():
        if k.upper() == tag: return v
    return None


def season_sig(c, eps, couples):
    """-> the cuts behind couple c's season file: one 'SxxEyy=segments' per episode it is in."""
    return ";".join(f"{ep}={seg_sig(plan_episode(ep, e, couples, False)[c])}"
                    for ep, e in eps.items() if any(x["label"] == c for x in e["cuts"]))


def find_sources(src_dir, episodes):
    """Map episode code -> file, matching 'S03E02' anywhere in the name (case-insensitive), one level deep."""
    files = []
    for root, dirs, names in os.walk(src_dir):
        if os.path.relpath(root, src_dir).count(os.sep) >= 1: dirs[:] = []
        files += [os.path.join(root, n) for n in names if n.lower().endswith(VIDEO_EXT)]
    found, problems = {}, []
    for ep, e in episodes.items():
        hits = [f for f in files if re.search(rf"(?<![a-z0-9]){ep}(?![0-9])", os.path.basename(f), re.I)]
        exact = [f for f in hits if os.path.basename(f) == e["source"]["file"]]
        if exact: hits = exact
        if len(hits) == 1: found[ep] = hits[0]
        elif hits: problems.append(f"{ep}: several files match, keep one: " + ", ".join(os.path.basename(h) for h in hits))
    return found, problems


def srt_ts(x):
    ms = int(round(x * 1000)); h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt(path):
    out = []
    txt = open(path, encoding="utf-8", errors="replace").read().replace("\r\n", "\n")
    for blk in txt.strip().split("\n\n"):
        lines = blk.strip().split("\n")
        i = next((k for k, l in enumerate(lines) if "-->" in l), None)
        if i is None or i + 1 >= len(lines): continue
        try:
            a, b = (parse_ts(x.strip().split()[0].replace(",", ".")) for x in lines[i].split("-->"))
        except (ValueError, IndexError):
            continue
        out.append((a, b, "\n".join(lines[i + 1:])))
    return out


def clip_srt(subs, items, path):
    """Write the subtitles that fall inside items, re-timed to the clip. Returns the cue count."""
    n, off, out = 0, 0.0, []
    for s, e in items:
        for a, b, txt in subs:
            if b <= s + 0.05 or a >= e - 0.05: continue
            n += 1
            out.append(f"{n}\n{srt_ts(max(a, s) - s + off)} --> {srt_ts(min(b, e) - s + off)}\n{txt}\n")
        off += e - s
    open(path, "w", encoding="utf-8").write("\n".join(out))
    return n


# ---------------------------------------------------------------- encode
def encoder_args(a):
    if a.encoder == "nvenc":
        return ["-c:v", "h264_nvenc", "-gpu", str(a.gpu), "-preset", "p6", "-tune", "hq", "-rc", "vbr",
                "-cq", str(a.quality if a.quality is not None else 20), "-b:v", "0", "-maxrate", "25M", "-bufsize", "50M",
                "-g", "96", "-profile:v", "high"]
    if a.encoder == "qsv":
        return ["-c:v", "h264_qsv", "-preset", "slower", "-global_quality", str(a.quality if a.quality is not None else 20)]
    if a.encoder == "videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-q:v", str(a.quality if a.quality is not None else 65)]
    return ["-c:v", "libx264", "-preset", a.preset, "-crf", str(a.quality if a.quality is not None else 18)]


def encode(job, a, tmp):
    src, streams, subs, items, out, title = job["src"], job["streams"], job["subs"], job["items"], job["out"], job["title"]
    part = out[:-len(EXT)] + ".partial" + EXT
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for s, e in items:
        if a.encoder == "nvenc": cmd += ["-hwaccel", "cuda", "-hwaccel_device", str(a.gpu)]
        cmd += ["-ss", f"{s:.6f}", "-t", f"{e - s:.6f}", "-i", src]
    n, nsub = len(items), 0
    if subs is not None:
        srt = os.path.join(tmp, os.path.basename(out) + ".srt")
        nsub = clip_srt(subs, items, srt)
        if nsub: cmd += ["-i", srt]
    v, au = streams["v"], streams["a"]
    fc = "".join(f"[{i}:{v}]setpts=PTS-STARTPTS[v{i}];[{i}:{au}]aresample=48000,asetpts=PTS-STARTPTS[a{i}];" for i in range(n))
    fc += "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]"]
    if nsub: cmd += ["-map", f"{n}:0", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
    cmd += encoder_args(a)
    cmd += ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-metadata:s:a:0", "language=eng",
            "-metadata", f"title={title}", "-metadata", f"{TAG}={seg_sig(items)}"] + MP4_FLAGS + [part]
    t0 = time.time()
    r = run(cmd)
    if r.returncode != 0:
        if os.path.exists(part): os.remove(part)
        return False, (r.stderr.strip().splitlines() or ["ffmpeg failed"])[-1]
    want = sum(e - s for s, e in items)
    got = media_duration(ffprobe(part))
    if got is None:
        os.remove(part)
        return False, "ffmpeg wrote an unreadable file"
    os.replace(part, out)
    short = f"  (only {got:.1f}s of {want:.1f}s: source file shorter than the cut list?)" if want - got > 0.5 else ""
    return True, f"{got / 60:5.1f} min in {time.time() - t0:4.0f}s{short}"


# ---------------------------------------------------------------- season files
def build_season(couple, title, files, out, season, sig):
    """files: [(episode, episode title, path)] -> one file with a chapter per episode (stream copy)."""
    tmp = tempfile.mkdtemp(prefix="cut-season-")
    try:
        lst, meta = os.path.join(tmp, "list.txt"), os.path.join(tmp, "meta.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for _, _, p in files:
                f.write("file '" + os.path.abspath(p).replace("'", "'\\''") + "'\n")
        esc = lambda x: re.sub(r"([=;#\\\n])", r"\\\1", x)
        t, ch = 0.0, [";FFMETADATA1", f"title={esc(title)} - {season}"]
        for ep, ept, p in files:
            d = media_duration(ffprobe(p)) or 0
            name = f"{ep} - {ept}" if ept else ep
            ch += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(t * 1000)}", f"END={int((t + d) * 1000)}", f"title={esc(name)}"]
            t += d
        open(meta, "w", encoding="utf-8").write("\n".join(ch) + "\n")
        ch.insert(2, f"{SEASON_TAG}={esc(sig)}")
        open(meta, "w", encoding="utf-8").write("\n".join(ch) + "\n")
        part = out[:-len(EXT)] + ".partial" + EXT
        r = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "concat", "-safe", "0", "-i", lst,
                 "-i", meta, "-map", "0", "-map_metadata", "1", "-map_chapters", "1", "-c", "copy"] + MP4_FLAGS + ["-y", part])
        if r.returncode != 0:
            if os.path.exists(part): os.remove(part)
            return False, (r.stderr.strip().splitlines() or ["ffmpeg failed"])[-1]
        got = media_duration(ffprobe(part))
        if got is None or abs(got - t) > 2 or clip_tag(ffprobe(part), SEASON_TAG) != sig:
            os.remove(part)
            return False, f"season file came out wrong ({got}s of {t:.1f}s, or tag missing); episode clips kept"
        os.replace(part, out)
        return True, f"{len(files):2d} eps {t / 60:6.1f} min"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, add_help=False)
    ap.add_argument("cuts", nargs="+", help="cuts.json (with --validate: any number of them)")
    ap.add_argument("source", nargs="?", help="folder containing episode files")
    ap.add_argument("-o", "--out", help="output folder")
    ap.add_argument("--validate", action="store_true", help="validate the cuts.json file only")
    ap.add_argument("--check", action="store_true", help="check which episode files were provided against the cut list")
    ap.add_argument("--dry-run", action="store_true", help="show what would be encoded, but don't encode anything")
    ap.add_argument("-e", "--episodes", nargs="*", help="only these episodes (S03E02 or E02)")
    ap.add_argument("--couples", nargs="*", help="only these couples (key or part of it, e.g. DARCEY)")
    ap.add_argument("--no-extras", action="store_true", help="don't make the EXTRAS files")
    ap.add_argument("--keep-episodes", action="store_true", help="keep each couple's per-episode clips after its season file is built")
    ap.add_argument("--no-season", action="store_true", help="don't build the season files (used with --keep-episodes)")
    ap.add_argument("--force", action="store_true", help="re-encode everything, even clips that are up to date")
    ap.add_argument("--encoder", choices=["x264", "nvenc", "qsv", "videotoolbox"], default="x264",
                    help="x264 (CPU, default), nvenc (NVIDIA), qsv (Intel), videotoolbox (Mac)")
    ap.add_argument("--quality", type=int, help="x264 CRF (default 18) / nvenc CQ (20) / qsv (20) / videotoolbox q (65)")
    ap.add_argument("--preset", default="medium", help="x264 preset (default medium)")
    ap.add_argument("--gpu", type=int, default=0, help="GPU index for nvenc")
    ap.add_argument("-j", "--jobs", type=int, help="clips encoded at once (default 1)")
    ap.add_argument("-h", "--help", action="help", help="show help message and exit")
    a = ap.parse_args()
    if a.no_season: a.keep_episodes = True      # no season file to replace them, so the episode clips stay

    if a.validate:
        bad = 0
        for p in a.cuts + ([a.source] if a.source else []):
            doc, err, warn = load_cuts(p)
            for w in warn: print(f"  warn  {p}: {w}")
            for x in err: print(f"  ERROR {p}: {x}")
            if doc and not err:
                print(f"ok  {p}: {len(doc['episodes'])} episodes, {len(doc['couples'])} couples")
            bad += bool(err)
        sys.exit(1 if bad else 0)

    if len(a.cuts) == 2 and not a.source: a.cuts, a.source = a.cuts[:1], a.cuts[1]
    if len(a.cuts) != 1 or not a.source: ap.error("give one cuts.json and your source folder")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool): sys.exit(f"{tool} not found on PATH")
    doc, err, warn = load_cuts(a.cuts[0])
    if err: sys.exit("cut list has errors:\n  " + "\n  ".join(err))
    season = f"S{doc['season']:02d}"
    couples, eps_all = doc["couples"], doc["episodes"]
    eps = dict(eps_all)
    if a.episodes:
        want = {x.upper() if x.upper().startswith("S") else season + x.upper() for x in a.episodes}
        unknown = want - set(eps)
        if unknown: sys.exit(f"not in the cut list: {', '.join(sorted(unknown))}")
        eps = {k: v for k, v in eps.items() if k in want}
    pick = None
    if a.couples:
        pick = {c for c in couples if any(x.upper() in c.upper() for x in a.couples)}
        if not pick: sys.exit("no couple matches " + " ".join(a.couples))
    out_root = a.out or os.path.join("output", season)
    jobs_n = a.jobs or 1

    # 1. match source files
    found, problems = find_sources(a.source, eps)
    print(f"{doc['show']} {season} - {len(eps)} episode(s)")
    if doc.get("skipped"): print("  not split by design: " + ", ".join(f"{k} ({v})" for k, v in doc["skipped"].items()))
    infos = {}
    for ep, e in eps.items():
        if ep not in found:
            if not any(p.startswith(ep) for p in problems): problems.append(f"{ep}: no file with '{ep}' in its name")
            continue
        p = found[ep]; info = ffprobe(p)
        if media_duration(info) is None:
            problems.append(f"{ep}: ffprobe can't read {os.path.basename(p)}"); continue
        infos[ep] = (p, info)
        print(f"  {ep}  {os.path.basename(p)}")
    if problems:
        print("\nproblems:\n  " + "\n  ".join(problems))
        if a.check or not infos: sys.exit(1)
        print("continuing with the episodes that matched\n")
    if a.check:
        print("all episodes found"); return

    # 2. plan clips; a couple whose season file already matches the cut list needs nothing
    SD = os.path.join(out_root, "season")
    current = set()
    if not a.force and not a.no_season:
        for c in couples:
            sf = os.path.join(SD, f"{c}_{season}{EXT}")
            if os.path.exists(sf) and clip_tag(ffprobe(sf), SEASON_TAG) == season_sig(c, eps_all, couples):
                current.add(c)
    jobs, stale = [], []
    for ep, (src, info) in infos.items():
        e = eps[ep]; streams = {}
        for s in info["streams"]:
            t = s["codec_type"][0]
            if t in "vas" and t not in streams:
                if t == "s" and s.get("codec_name") not in ("subrip", "ass", "ssa", "mov_text", "webvtt", "text"): continue
                streams[t] = s["index"]
        if "v" not in streams or "a" not in streams:
            print(f"  {ep}: no video or audio stream, skipped"); continue
        D = os.path.join(out_root, ep)
        groups = plan_episode(ep, e, couples, extras=not a.no_extras)
        # clips this cut list no longer has (a couple removed from an episode)
        if os.path.isdir(D) and not pick:
            keep = {f"{ep}_{lab}{EXT}" for lab in plan_episode(ep, e, couples, True)}
            stale += [os.path.join(D, f) for f in os.listdir(D)
                      if re.fullmatch(rf"{ep}_[A-Za-z0-9_-]+\.mp4", f) and f not in keep]
        for lab, items in groups.items():
            if pick and lab not in pick: continue
            if lab in current: continue
            out = os.path.join(D, f"{ep}_{lab}{EXT}")
            if os.path.exists(out) and not a.force and clip_tag(ffprobe(out)) == seg_sig(items):
                continue
            who = couples[lab]["title"] if lab in couples else "Extras"
            jobs.append({"ep": ep, "label": lab, "src": src, "streams": streams, "items": items, "out": out,
                         "title": f"{who} - {ep}" + (f" {e['title']}" if e.get("title") else ""),
                         "why": "changed cuts" if os.path.exists(out) else "new"})
    total = sum(e - s for j in jobs for s, e in j["items"])
    print(f"\n{len(jobs)} clip(s) to encode ({total / 60:.0f} min of video) with {a.encoder}, {jobs_n} at a time")
    for j in jobs:
        print(f"  {j['ep']} {j['label']:22s} {len(j['items'])} seg  {sum(e - s for s, e in j['items']) / 60:5.1f} min  ({j['why']})")
    for f in stale: print(f"  remove {f} (not in the cut list any more)")
    if a.dry_run: return

    # 3. encode, one episode's subtitles extracted once
    for f in stale: os.remove(f)
    tmp = tempfile.mkdtemp(prefix="cut-")
    failed = []
    try:
        subs_cache = {}
        for j in jobs:
            ep = j["ep"]
            if ep not in subs_cache:
                subs_cache[ep] = None
                if "s" in j["streams"]:
                    p = os.path.join(tmp, f"{ep}.srt")
                    r = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", j["src"],
                             "-map", f"0:{j['streams']['s']}", "-f", "srt", "-y", p])
                    if r.returncode == 0: subs_cache[ep] = parse_srt(p)
            j["subs"] = subs_cache[ep]
            os.makedirs(os.path.dirname(j["out"]), exist_ok=True)

        def work(j):
            ok, msg = encode(j, a, tmp)
            print(f"  {'ok  ' if ok else 'FAIL'} {j['ep']} {j['label']:22s} {msg}", flush=True)
            if not ok: failed.append(j)
        if jobs: print()
        with ThreadPoolExecutor(jobs_n) as ex:
            list(ex.map(work, jobs))
    except KeyboardInterrupt:
        sys.exit("\ninterrupted; finished clips are kept, run again to continue")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed: sys.exit(f"\n{len(failed)} clip(s) failed")

    # 4. season files: only for couples whose every episode clip exists
    if a.no_season: return
    print()
    for c, v in couples.items():
        if pick and c not in pick: continue
        if c in current: continue
        files, missing = [], []
        for ep, e in eps_all.items():
            if not any(x["label"] == c for x in e["cuts"]): continue
            p = os.path.join(out_root, ep, f"{ep}_{c}{EXT}")
            (files if os.path.exists(p) else missing).append((ep, e.get("title", ""), p))
        out = os.path.join(SD, f"{c}_{season}{EXT}")
        if missing:
            print(f"  season {c:22s} waiting for {', '.join(m[0] for m in missing)}"); continue
        os.makedirs(SD, exist_ok=True)
        ok, msg = build_season(c, v["title"], files, out, season, season_sig(c, eps_all, couples))
        print(f"  season {'ok  ' if ok else 'FAIL'} {c:22s} {msg}")
        if ok and not a.keep_episodes:
            for _, _, p in files:
                os.remove(p)
                try: os.rmdir(os.path.dirname(p))      # only if the episode folder is now empty
                except OSError: pass


if __name__ == "__main__":
    main()
