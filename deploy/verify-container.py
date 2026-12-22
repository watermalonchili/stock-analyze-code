#!/usr/bin/env python3
"""Run inside /app: python verify-container.py --output /tmp/verify.json.

Exit 0 if no failures, 1 otherwise. Skips are explicit. Only trusted bundled
checkpoints should be used (PyTorch checkpoint deserialization executes code).
"""
import argparse
import gc
import io
import json
import math
import os
import re
from pathlib import Path
import shutil
import sys
import tempfile
import time
import uuid


class VerificationError(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise VerificationError(reason)


def redact_diagnostic(message):
    """Redact credential values before limiting diagnostic length."""
    secrets = sorted({
        value for name, value in os.environ.items()
        if value and any(marker in name.upper() for marker in ("KEY", "TOKEN", "PASSWORD"))
    }, key=len, reverse=True)
    message = str(message)
    if secrets:
        pattern = re.compile("|".join(re.escape(value) for value in secrets))
        message = pattern.sub("REDACTED", message)
    message = re.sub(r"sk-[A-Za-z0-9_-]+", "REDACTED", message)
    return message[:700]


def response_diagnostic(status, data):
    """Retain only the API's explicit error/message fields, never its body."""
    parts = ["HTTP " + str(status)]
    if isinstance(data, dict):
        for key in ("msg", "error"):
            value = data.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("msg")
            if isinstance(value, str) and value:
                parts.append(key + "=" + value)
    return redact_diagnostic(" | ".join(parts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--with-llm", action="store_true")
    parser.add_argument("--train-yolo", action="store_true")
    parser.add_argument("--only-prefix", action="append", default=[],
                        help="run matching check names; repeat to select multiple prefixes")
    args = parser.parse_args()
    output = args.output.resolve()
    root = Path(__file__).resolve().parent
    records = []
    report = {"checks": records, "options": {
        "with_llm": args.with_llm, "train_yolo": args.train_yolo,
        "only_prefix": args.only_prefix}, "device": "cpu"}

    def selected(name):
        return not args.only_prefix or any(name.startswith(prefix) for prefix in args.only_prefix)

    # Dependent checks need actual fixture creation, even in a targeted run.
    dependencies = {
        "/api/generate_synthetic_samples:valid": ("/api/extract_skeleton:valid",),
        "/api/analyze_stock_history:valid": ("/api/extract_skeleton:valid",),
        "/api/train_yolo:valid": ("/api/extract_skeleton:valid",),
        "/get_brush_info:valid": ("/save_brush_record:valid",),
        "/update_brush_params:valid": ("/save_brush_record:valid",),
        "/get_all_screenshots:valid": ("/save_screenshot:valid",),
        "/get_screenshot/<path:filename>:valid": ("/save_screenshot:valid",),
        "/delete-files:valid": ("/save_screenshot:valid",),
        "/api/parse_custom_prompt:valid": ("llm_client_configuration",),
        "/find_similar_stocks_llm:valid": ("llm_client_configuration",),
    }
    required = {dependency for check, prerequisites in dependencies.items()
                if selected(check) for dependency in prerequisites}

    def run(name, action=None, skip=None):
        if not selected(name) and name not in required:
            records.append({"name": name, "status": "skipped",
                            "reason": "excluded by --only-prefix", "seconds": 0})
            return records[-1]
        os.write(saved[1], ("[verify] " + name + "\n").encode("utf-8"))
        start = time.monotonic()
        entry = {"name": name}
        if not selected(name):
            entry["dependency"] = True
        try:
            if skip:
                entry.update(status="skipped", reason=skip)
            else:
                detail = action()
                entry.update(status="passed", detail=detail)
        except VerificationError as exc:
            entry.update(status="failed", reason=redact_diagnostic(exc))
        except Exception as exc:
            entry.update(status="failed", reason=redact_diagnostic(
                type(exc).__name__ + ": " + str(exc)))
        entry["seconds"] = round(time.monotonic() - start, 3)
        records.append(entry)
        os.write(saved[1], ("[verify] " + entry["status"] + " " + name + "\n").encode("utf-8"))
        return entry

    os.environ.update(CUDA_VISIBLE_DEVICES="", MPLBACKEND="Agg",
                      OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    previous = Path.cwd()
    packaged_fonts = Path(os.environ.get('YOLO_CONFIG_DIR', str(Path.home() / '.config/Ultralytics')))
    # Suppress application and native-library logs, including third-party errors.
    saved = [os.dup(fd) for fd in (1, 2)]
    try:
        with open(os.devnull, "w") as sink:
            for fd in (1, 2):
                os.dup2(sink.fileno(), fd)
            with tempfile.TemporaryDirectory(prefix="container-verify-") as dirname:
                work = Path(dirname)
                os.environ["YOLO_CONFIG_DIR"] = str(work / "ultralytics")
                (work / 'ultralytics').mkdir()
                for filename in ('Arial.ttf', 'Arial.Unicode.ttf'):
                    source = packaged_fonts / filename
                    if source.is_file():
                        shutil.copyfile(source, work / 'ultralytics' / filename)
                os.environ["MPLCONFIGDIR"] = str(work / "matplotlib")
                os.chdir(work)
                verify(root, work, args, run, report)
    except Exception as exc:
        records.append({"name": "setup", "status": "failed",
                        "reason": redact_diagnostic(type(exc).__name__ + ": " + str(exc))})
    finally:
        os.chdir(previous)
        sys.stdout.flush()
        sys.stderr.flush()
        for fd, backup in zip((1, 2), saved):
            os.dup2(backup, fd)
            os.close(backup)
    if args.only_prefix and not any(
            item["name"].startswith(prefix) for item in records for prefix in args.only_prefix):
        records.append({"name": "selection", "status": "failed",
                        "reason": "no checks matched --only-prefix", "seconds": 0})
    report["summary"] = {stat: sum(r["status"] == stat for r in records)
                         for stat in ("passed", "failed", "skipped")}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                 allow_nan=False), encoding="utf-8")
    print(json.dumps(report["summary"]))
    return int(bool(report["summary"]["failed"]))


def verify(root, work, args, run, report):
    import numpy as np
    import pandas as pd
    import torch
    from PIL import Image
    import app as backend
    import few_shot_utils
    import json_config
    from few_shot_learning.yolo0623 import main as yolo

    torch.set_num_threads(1)
    require(not torch.cuda.is_available(), "CUDA must be disabled")
    model = "verify_" + uuid.uuid4().hex
    report["test_model"] = model
    models = json.loads((root / "modeListSelf.json").read_text(encoding="utf-8"))
    require(isinstance(models, list), "invalid model registry")
    # All writable code paths resolve within the temporary workspace.
    backend.__file__ = str(work / "app.py")
    backend.DATA_FOLDER = str(Path(backend.DATA_FOLDER).resolve())
    backend.FIVE_YEAR_DATA_FOLDER = str(Path(backend.FIVE_YEAR_DATA_FOLDER).resolve())
    backend.PROJECT_DIR = str(work)
    images = work / "few_shot_learning/version525/data/Images"
    backend.IMAGE_ROOT = str(images)
    backend.BRUSH_HISTORY_FILE = str(work / "brush_history.json")
    json_config.BASE_DIR = str(work)
    json_config.JSON_FILE_PATH = str(work / "modeListSelf.json")
    Path(json_config.JSON_FILE_PATH).write_text(json.dumps(models), encoding="utf-8")
    yolo.PROJECT_ROOT = str(work)
    # Both import spellings in app.py must resolve to the same patched module.
    require(sys.modules.get("few_shot_learning.yolo0623.main") is yolo,
            "YOLO module alias mismatch")
    backend.Config.OUTPUT_DIR = str(work / "yolo_results")
    require(Path(backend.__file__).parent == work and
            Path(yolo.PROJECT_ROOT) == work and Path(json_config.BASE_DIR) == work,
            "write isolation failed")
    sys.modules["main"] = yolo
    weights = work / "custom_modes"
    weights.mkdir()
    # Copy only known model artifacts; never link writable directories or files.
    for entry in models:
        name = str(entry["index"])
        require(Path(name).name == name and name not in (".", ".."),
                "invalid registry identifier")
        for suffix in (".npy", "_adapter.pth", "_yolo.pt", "_meta.json"):
            source = root / "custom_modes" / (name + suffix)
            if source.is_file():
                shutil.copyfile(source, weights / source.name)
        source = root / "few_shot_learning/version525/data/Images" / name / "meta.json"
        if source.is_file():
            target = images / name / "meta.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    # Scan every bundled checkpoint independently of registry synchronisation.
    yolo_sources = sorted((root / "custom_modes").glob("*_yolo.pt"))
    yolo_names = [source.name[:-len("_yolo.pt")] for source in yolo_sources]
    report["yolo_inventory"] = {"expected": 19, "found": len(yolo_names),
                                "names": yolo_names,
                                "registered_yolo_count": sum(bool(e.get("is_yolo")) for e in models),
                                "registered_total_count": len(models)}
    run("yolo_inventory", lambda: require(len(yolo_names) == 19,
                                          "expected 19 YOLO checkpoints"))
    for source in yolo_sources:
        destination = weights / source.name
        if not destination.exists():
            shutil.copyfile(source, destination)
        name = source.name[:-len("_yolo.pt")]
        source_meta = root / "few_shot_learning/version525/data/Images" / name / "meta.json"
        if source_meta.is_file():
            target_meta = images / name / "meta.json"
            target_meta.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_meta, target_meta)
    # Current inference engine uses resnet50(weights=None); legacy meta-training
    # uses IMAGENET1K_V1. Never invoke legacy training or permit a download.
    cache = Path(torch.hub.get_dir()) / "checkpoints" / "resnet50-0676ba61.pth"
    base_adapter = root / "kline_adapter.pth"
    report["legacy_prerequisites"] = {
        "imagenet_cache_present": cache.is_file(),
        "base_adapter_present": base_adapter.is_file(),
        "legacy_training": "disabled",
    }
    from unittest.mock import patch
    def offline_download(*_args, **_kwargs):
        raise RuntimeError("network checkpoint download prohibited")
    # Fail closed if a future inference implementation tries to download.
    download_guard = patch("torch.hub.download_url_to_file", side_effect=offline_download)
    download_guard.start()
    # In this release inference uses weights=None; missing ImageNet cache only
    # affects disabled meta-training. An adapter alone cannot establish quality.
    report["legacy_prerequisites"]["feedback_scope"] = "functional only; random backbone, no quality claim"
    client = backend.app.test_client()
    routes = {rule.rule for rule in backend.app.url_map.iter_rules()
              if rule.endpoint != "static"}
    report["routes"] = sorted(routes)
    run("route_inventory", lambda: require(len(routes) == 23, "expected 23 explicit routes"))

    def request(path, payload=None, *, get=False, reject=False, **kwargs):
        response = (client.get(path, **kwargs) if get else
                    client.post(path, json=payload, **kwargs) if payload is not None else
                    client.post(path, **kwargs))
        data = response.get_json(silent=True)
        if reject:
            require(response.status_code < 500, response_diagnostic(response.status_code, data))
            require(response.status_code >= 400 or
                    isinstance(data, dict) and
                    (data.get("success") is False or "error" in data),
                    "missing parameters accepted")
            return {"http_status": response.status_code}
        else:
            if response.status_code != 200:
                raise VerificationError(response_diagnostic(response.status_code, data))
            require(isinstance(data, dict), "HTTP 200: expected JSON object")
            if data.get("success") is False or "error" in data:
                raise VerificationError(response_diagnostic(response.status_code, data))
        return data

    def check(path, payload=None, assertion=None, get=False, skip=None):
        def action():
            data = request(path, payload, get=get)
            if assertion:
                return assertion(data)
        run(path + ":valid", action, skip)

    # Route-specific invalid requests that cannot enter training or LLM paths.
    for route in sorted(routes):
        if route in ("/get_modeListSelf_new", "/api/default_search_stock_pool",
                     "/get_all_screenshots"):
            run(route + ":missing", skip="GET has no required parameters")
        elif route == "/get_screenshot/<path:filename>":
            run(route + ":missing", lambda: request(
                "/get_screenshot/" + model + "/missing.png", get=True, reject=True))
        elif route == "/save_screenshot":
            run(route + ":missing", lambda: request(route, reject=True))
        elif route == "/save_brush_record":
            # Current handler writes a null-key record; isolate and report defect.
            run(route + ":missing", lambda: request(route, {}, reject=True))
        elif route == "/find_similar_stocks_llm":
            run(route + ":missing", lambda: request(route, {"dtw_threshold": -1}, reject=True))
        elif route == "/detect_logic_pattern":
            # Empty date handling enters the engine before validation.
            run(route + ":missing", lambda: request(route, {}, reject=True))
        elif route == "/api/calibrate_features":
            run(route + ":missing", lambda: require(
                request(route, {})["updated_features"] == [], "expected empty calibration"))
        elif route == "/api/realtime_scan":
            def empty_realtime():
                data = request(route, {})
                require(data["result"] == [] and data["count"] == 0 and
                        data["stats"]["total"] == 0, "expected empty scan")
            run(route + ":missing", empty_realtime)
        else:
            run(route + ":missing", lambda route=route: request(route, {}, reject=True))
    check("/get_modeListSelf_new", get=True,
          assertion=lambda d: require(d["data"] == models, "registry differs"))
    check("/api/default_search_stock_pool", get=True,
          assertion=lambda d: require(len(set(d["stock_pool"])) == 1000, "expected 1000 codes"))

    df = backend.get_stock_data("000021.SZ", None, None, data_folder=backend.DATA_FOLDER)
    require(df is not None and len(df) >= 60, "000021 requires 60 trading days")
    df = df.sort_values("trade_date").tail(60).copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.strftime("%Y-%m-%d")
    rows = json.loads(df.to_json(orient="records"))
    start, end = rows[0]["trade_date"], rows[-1]["trade_date"]
    report["segment"] = {"code": "000021", "start": start, "end": end, "rows": len(rows)}
    dates = {"target_code": "000021", "target_start_date": start, "target_end_date": end}
    scan = {"mode_index": model, "stock_pool": ["000021"], "start_date": start, "end_date": end}
    points = []
    def skeleton():
        points.extend(request("/api/extract_skeleton", {
            "target_code": "000021", "start_date": start, "end_date": end})["points"])
        require(2 <= len(points) <= 60, "invalid skeleton count")
        require(all(start <= p["date"] <= end and math.isfinite(p["price"])
                    and p["price"] > 0 for p in points), "invalid skeleton points")
    run("/api/extract_skeleton:valid", skeleton)
    check("/api/search_segment_features", dates, lambda d: require(
        len(d["features"]) == len(backend.SEARCH_FEATURE_LABELS) and
        all(math.isfinite(f["value"]) for f in d["features"]), "invalid features"))
    ratings = [{"rating": 5, "recent_data_raw": rows[i:i+40]} for i in (0, 10, 20)]
    def calibration(d):
        values = []
        for rating in ratings:
            closes = np.array([r["close"] for r in rating["recent_data_raw"]])
            values.append(float(np.std(np.diff(closes) / closes[:-1]) * 100))
        center, sigma = float(np.mean(values)), float(np.std(values))
        require(len(d["updated_features"]) == 1, "expected one calibrated feature")
        result = d["updated_features"][0]
        require(all(abs(result[key] - round(expected, 2)) < 0.011 for key, expected in
                    (("center", center), ("min", center - 1.96*sigma),
                     ("max", center + 1.96*sigma))), "calibration differs from expected interval")
    check("/api/calibrate_features", {"ratings": ratings,
          "current_features": [{"desc": "\u6ce2\u52a8", "center": 1, "min": 0, "max": 2}]},
          calibration)
    def generated(d):
        samples = d["synthetic_results"]
        require(len(samples) == 2, "expected two synthetic samples")
        for sample in samples:
            series = sample["recent_data_raw"]
            require(len(series) > 1 and all(
                0 < r["low"] <= min(r["open"], r["close"]) <=
                max(r["open"], r["close"]) <= r["high"] and
                all(math.isfinite(r[k]) for k in ("open", "high", "low", "close"))
                for r in series), "invalid synthetic OHLC")
    check("/api/generate_synthetic_samples", {"seeds": [rows], "num_samples": 2,
          "condition_skeleton": points}, generated)
    meta = {"analysisMode": "KLINE", "segmentData": [rows], "custom_skeleton": points}
    target = images / model / "meta.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(meta), encoding="utf-8")
    check("/api/get_model_meta", {"model_name": model},
          lambda d: require(d["meta"] == meta, "metadata mismatch"))
    brush = dict(meta, code='000021', timestamp=model, startDate=start, endDate=end,
                 dynamicFeatures=[{"desc": "\u6ce2\u52a8\u5e45\u5ea6", "value": 1}])
    check("/save_brush_record", brush)
    check("/get_brush_info", {"timestamp": model},
          lambda d: require(d["info"]["segmentData"] == [rows] and
                            d['info'].get('code') == '000021', "brush data mismatch"))
    def update():
        request("/update_brush_params", {"timestamp": model, "new_volatility": 3})
        info = request("/get_brush_info", {"timestamp": model})["info"]
        require(info["dynamicFeatures"][0]["value"] == 3, "brush update mismatch")
    run("/update_brush_params:valid", update)
    def concurrent_records():
        from concurrent.futures import ThreadPoolExecutor
        def save(index):
            payload = dict(brush, timestamp=model + '_' + str(index))
            with backend.app.test_client() as worker:
                response = worker.post('/save_brush_record', json=payload)
                require(response.status_code == 200 and response.json.get('success'),
                        'concurrent record save failed')
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(save, range(24)))
        from state_store import read_state, write_state
        history = read_state(backend.BRUSH_HISTORY_FILE, {})
        require(all(model + '_' + str(i) in history for i in range(24)),
                'concurrent record update lost')
        link = work / 'state-link.json'
        link.symlink_to(Path(backend.BRUSH_HISTORY_FILE))
        write_state(link, history)
        require(link.is_symlink() and read_state(link, {}) == history,
                'atomic update replaced persistent state symlink')
        return {'concurrent_saves': 24, 'symlink_preserved': True}
    run('persistent_state_concurrency', concurrent_records)
    png = io.BytesIO()
    Image.new("RGB", (12, 12), "red").save(png, format="PNG")
    content = png.getvalue()
    run("/save_screenshot:valid", lambda: require(
        request("/save_screenshot", data={"folder": model,
                "file": (io.BytesIO(content), "check.png")})["filename"] == "check.png",
        "upload mismatch"))
    run("/get_all_screenshots:valid", lambda: require(
        request("/get_all_screenshots?folder=" + model, get=True)["count"] == 1,
        "image count mismatch"))
    run("/get_screenshot/<path:filename>:valid", lambda: require(
        client.get("/get_screenshot/" + model + "/check.png").data == content,
        "image bytes differ"))
    def delete():
        request("/delete-files", {"folderPath": "/public/" + model})
        require(request("/get_all_screenshots?folder=" + model, get=True)["count"] == 0,
                "screenshot cleanup failed")
    run("/delete-files:valid", delete)
    def load_yolo(name):
        try:
            loaded = yolo.load_yolo_model(name)
            require(loaded is not None, "missing YOLO checkpoint")
            parameters = list(loaded.model.parameters())
            require(bool(parameters) and all(p.device.type == "cpu" for p in parameters),
                    "checkpoint not loaded on CPU")
            require(all(torch.isfinite(p).all().item() for p in parameters),
                    "non-finite checkpoint parameters")
        finally:
            yolo._yolo_models.clear()
            gc.collect()

    for name in yolo_names:
        run("yolo_checkpoint:" + name, lambda name=name: load_yolo(name))

    def load_model(entry):
        name = str(entry["index"])
        if entry.get("is_yolo"):
            require(name in yolo_names, "registered YOLO checkpoint missing")
            # Actual compatibility is reported in yolo_checkpoint separately.
            return {"checkpoint": name + "_yolo.pt"}
        prototype = np.load(weights / (name + ".npy"), allow_pickle=False)
        require(prototype.size > 0 and np.isfinite(prototype).all(), "invalid prototype")
        adapter = weights / (name + "_adapter.pth")
        require(adapter.is_file(), "missing adapter")
        # Validate state dictionary against the actual local adapter architecture.
        network = few_shot_utils.FewShotKLineModel()
        network.adapter.load_state_dict(torch.load(adapter, map_location="cpu"))
        del network
        gc.collect()

    for entry in models:
        run("registered_model:" + str(entry["index"]),
            lambda entry=entry: load_model(entry),
            skip=None)

    def result(d):
        require(isinstance(d["result"], list) and d["count"] == len(d["result"]),
                "invalid scan count")
        for hit in d["result"]:
            require(0 <= hit["similarity"] <= 1 and hit["stock_code"] == "000021",
                    "invalid scan result")
        return {"hits": len(d["result"])}

    def realtime_result(d):
        hits, stats = d["result"], d["stats"]
        require(isinstance(hits, list) and stats["total"] == 1 and
                0 <= stats["pass_rule"] <= stats["pass_visual"] <= stats["total"]
                and d["count"] == stats["pass_rule"] and len(hits) == d["count"],
                "invalid realtime counts")
        for hit in hits:
            require(hit["stock_code"] == "000021" and
                    0 <= hit["dtw_daily"] <= 1 and 0 <= hit["dtw_weekly"] <= 1
                    and len(hit["recent_data_daily"]) == 60,
                    "invalid realtime result")
        return {"hits": len(hits), "scanned": stats["total"]}

    if yolo_names:
        # Prefer a registered model; otherwise exercise an unregistered checkpoint.
        name = next((str(e["index"]) for e in models
                     if e.get("is_yolo") and str(e["index"]) in yolo_names), yolo_names[0])
        def detect():
            with patch.object(yolo, "detect_pattern_yolo", wraps=yolo.detect_pattern_yolo) as observed:
                data = request("/api/detect_yolo_pattern", dict(scan, mode_index=name, start_date='2024-01-01'))
                require(observed.call_count == 1, "YOLO inference was not executed")
            return result(data)
        run("/api/detect_yolo_pattern:valid", detect)
        def realtime():
            calls = []
            original = yolo.detect_pattern_yolo
            def observed(*positional, **keyword):
                hits = original(*positional, **keyword)
                calls.append(len(hits))
                return hits
            with patch.object(yolo, "detect_pattern_yolo", side_effect=observed):
                data = request("/api/realtime_scan", dict(
                    scan, mode_index=name, brush_start=start, brush_end=end))
            require(len(calls) == 1, "realtime did not complete actual YOLO inference")
            return dict(realtime_result(data), yolo_hits=calls[0])
        run("/api/realtime_scan:valid", realtime)
    else:
        for path in ("/api/detect_yolo_pattern", "/api/realtime_scan"):
            run(path + ":valid", skip="no YOLO checkpoint")

    def history_result(d):
        require(d["stock_code"] == "000021" and len(d["full_history"]) >= 60 and
                isinstance(d["matches"], list) and d["max_future"] == 20,
                "invalid history")
        for match in d["matches"]:
            require(0 <= match["dtw_score"] <= 1 and
                    len(match["match_data"]) >= 2 and
                    3 <= len(match["future_data"]) <= 20 and
                    len(match["future_data"]) == len(match["norm_path_full"])
                    == len(match["future_dates"]) and
                    match["end_date"] < match["future_dates"][0],
                    "invalid historical match")
        return {"matches": len(d["matches"]), "history_rows": len(d["full_history"])}

    check("/api/analyze_stock_history", {"stock_code": "000021", "mode_index": model},
          history_result)
    if yolo_names:
        metadata = images / name / "meta.json"
        if metadata.is_file():
            run("/api/analyze_stock_history:yolo", lambda: history_result(request(
                "/api/analyze_stock_history", {"stock_code": "000021", "mode_index": name})))
        else:
            run("/api/analyze_stock_history:yolo", skip="registered YOLO metadata unavailable")
    # Exercise actual inference only with local prerequisites; no synthetic success.
    legacy_sources = sorted((root / "custom_modes").glob("*_adapter.pth"))
    legacy_candidates = [source for source in legacy_sources
                         if (source.parent / (source.name[:-len("_adapter.pth")] + ".npy")).is_file()]
    if legacy_candidates:
        source = legacy_candidates[0]
        legacy_name = source.name[:-len("_adapter.pth")]
        shutil.copyfile(source, weights / source.name)
        shutil.copyfile(source.parent / (legacy_name + ".npy"), weights / (legacy_name + ".npy"))
        check("/detect_logic_pattern", dict(scan, mode_index=legacy_name), result)
    else:
        run("/detect_logic_pattern:valid", skip="blocked: no paired legacy adapter and prototype")
    feedback_adapter = base_adapter if base_adapter.is_file() else (
        legacy_candidates[0] if legacy_candidates else None)
    if feedback_adapter:
        shutil.copyfile(feedback_adapter, weights / (model + "_adapter.pth"))
    report["legacy_prerequisites"]["feedback_adapter_present"] = bool(feedback_adapter)
    check("/submit_feedback", {"mode_index": model, "feedback_type": "like",
                              "recent_data": rows},
          lambda d: require(d["total_count"] == 1 and
                            len(list((weights / "feedback" / model / "positive").glob("*.npy"))) == 1,
                            "feedback count mismatch"))
    llm_skip = None if args.with_llm else "requires --with-llm"
    if args.with_llm:
        def configure_llm():
            import llm_agent
            llm_agent.client = llm_agent.client.with_options(timeout=30.0, max_retries=0)
        configuration = run("llm_client_configuration", configure_llm)
        if configuration["status"] == "failed":
            llm_skip = "blocked: client configuration failed"

    def parsed_features(d):
        features = d["features"]
        require(isinstance(features, list) and 1 <= len(features) <= 3, "invalid feature count")
        require(all(isinstance(f["desc"], str) and bool(f["desc"]) and
                    isinstance(f["hasValue"], bool) and
                    (not f["hasValue"] or isinstance(f["value"], (int, float))
                     and math.isfinite(f["value"]) and isinstance(f["unit"], str))
                    for f in features), "invalid parsed feature structure")
    check("/api/parse_custom_prompt", {"text": "\u4e0a\u6da820%"},
          parsed_features, skip=llm_skip)
    check("/find_similar_stocks_llm", dict(dates, stock_pool=["000021"],
          search_start_date=start, search_end_date=end, dtw_threshold=0.8),
          lambda d: require(isinstance(d.get("result"), list) and
                            d["count"] == len(d["result"]) and
                            d["target_code"] == "000021" and
                            len(d["base_segment"]) == 60 and
                            d["target_skeleton_count"] >= 2,
                            "invalid history results"),
          skip=llm_skip)
    run("/train_custom_model:valid", skip="legacy training disabled; missing-sample API validation only")
    run("/train_custom_model:isolated_path", lambda: require(
        (images / model).resolve().is_relative_to(work) and
        Path(json_config.JSON_FILE_PATH).resolve().is_relative_to(work),
        "legacy training paths outside temporary workspace"))
    def train():
        shutil.copyfile(root / "yolov8n.pt", work / "yolov8n.pt")
        data = request("/api/train_yolo", {"mode_index": model, "epochs": 1,
                       "segments": [rows[i:i+40] for i in (0, 5, 10, 15, 20)],
                       "negative_segments": [rows[:40]], "custom_skeleton": points})
        require(Path(data["model_path"]).resolve() == weights / (model + "_yolo.pt"),
                "unexpected model path")
        require(yolo.load_yolo_model(model) is not None, "trained checkpoint cannot load")
        require(any(e["index"] == model for e in json_config.read_json_data()),
                "trained model not registered")
    run("/api/train_yolo:valid", train, None if args.train_yolo else "requires --train-yolo")
    if backend._LLM_SCAN_POOL is not None:
        backend._LLM_SCAN_POOL.shutdown(wait=True, cancel_futures=True)
    download_guard.stop()


if __name__ == "__main__":
    sys.exit(main())
