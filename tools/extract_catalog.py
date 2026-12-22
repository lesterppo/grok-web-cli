#!/usr/bin/env python3
"""Extract the grok.com operation catalog from downloaded JS bundles.

Pass 1: generated REST client operations
  async <op>Raw(...) { ... this.request({path:"/rest/...", method:"POST",
  query:..., body:<serializer>}) }
Pass 2: remaining /rest/ + /api/ path strings with a nearby method literal
  (fetch wrappers, app-deployer/media clients); method marked inferred.
Outputs catalog JSON with operation, method, path, params, body fields.
"""
import json, pathlib, re, sys
from collections import Counter

bundle_dir = pathlib.Path(sys.argv[1])
out_path = pathlib.Path(sys.argv[2])

ops = {}

def record(entry):
    key = (entry["method"], entry["path"])
    score = (bool(entry["operation"]), len(entry["query_params"]),
             len(entry["body_fields"] or []), not entry.get("inferred"))
    prev = ops.get(key)
    if prev is None or score > prev[0]:
        ops[key] = (score, entry)

def body_fields_of(seg):
    bm = re.search(r'body:function\(e,[^)]*\)\{return null==e\?e:\{', seg)
    if not bm:
        return ["<raw>"] if "body:e.body" in seg else None
    seg = seg[bm.end():bm.end() + 6000]
    fields, depth, i = [], 0, 0
    token = re.compile(r'([A-Za-z_][A-Za-z0-9_]*):')
    while i < len(seg):
        ch = seg[i]
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0:
            tm = token.match(seg, i)
            if tm and (i == 0 or seg[i - 1] in ",{"):
                fields.append(tm.group(1))
                i = tm.end()
                continue
        i += 1
    return fields

all_strings = set()
for p in sorted(bundle_dir.glob("*.js")):
    s = p.read_text(errors="replace")
    all_strings.update("/" + x for x in re.findall(
        r'"/((?:rest|api)/[A-Za-z0-9_./${}-]+)"', s))
    # Pass 1: per-operation segments
    starts = [(m.start(), m.group(1))
              for m in re.finditer(r'async ([A-Za-z0-9_]+)Raw\(', s)]
    for idx, (start, op) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else start + 8000
        seg = s[start:min(end, start + 8000)]
        pm = re.search(r'path:"(/(?:rest|api)/[^"]+)"', seg)
        mm = re.search(r'method:"(GET|POST|PUT|PATCH|DELETE)"', seg)
        if not pm or not mm:
            continue
        path = pm.group(1)
        record({
            "operation": op, "method": mm.group(1), "path": path,
            "path_params": re.findall(r"\{([A-Za-z0-9_]+)\}", path),
            "query_params": sorted(set(re.findall(
                r'null!=e\.([A-Za-z0-9_]+)&&\(o\.\1=', seg))),
            "body_fields": body_fields_of(seg) if mm.group(1) != "GET" else None,
        })
    # Pass 2: path strings with nearby method literal (either direction)
    for m in re.finditer(r'"/((?:rest|api)/[A-Za-z0-9_./${}-]+)"', s):
        path = "/" + m.group(1)
        if any(e["path"] == path for _, e in ops.values()):
            continue
        window = s[max(0, m.start() - 400):m.start() + 600]
        mm = re.search(r'method:"(GET|POST|PUT|PATCH|DELETE)"', window) or \
            re.search(r'method:\s*"(GET|POST|PUT|PATCH|DELETE)"', window)
        if mm:
            record({
                "operation": None, "method": mm.group(1), "path": path,
                "path_params": re.findall(r"\{([A-Za-z0-9_]+)\}", path),
                "query_params": [], "body_fields": None, "inferred": True,
            })

catalog = sorted((e for _, e in ops.values()),
                 key=lambda e: (e["path"], e["method"]))
cat_paths = {e["path"] for e in catalog}
unmapped = sorted(all_strings - cat_paths)
out_path.write_text(json.dumps({
    "source": "grok.com JS bundles (generated REST client + fetch wrappers)",
    "count": len(catalog), "operations": catalog,
    "unmapped_paths": unmapped}, indent=1))
print(len(catalog), "operations", Counter(e["method"] for e in catalog))
print("body_fields:", sum(1 for e in catalog if e["body_fields"]),
      "| named:", sum(1 for e in catalog if e["operation"]),
      "| inferred:", sum(1 for e in catalog if e.get("inferred")),
      "| unmapped paths:", len(unmapped))
