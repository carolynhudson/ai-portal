"""Read the smoke run's layer/events reports: what the reference did, and what
each event layer's measured rise was."""
import json
import sys

p = sys.argv[1]
d = json.load(open(p))
for c in d["candidates"]:
    st = c.get("style") or {}
    print("=" * 100)
    print("%s arm %s seed %s verdict %s" % (c["id"], c["arm"], c["seed"], c["verdict"]))
    for key in ("layers", "events"):
        ly = st.get(key)
        if not ly:
            continue
        print("-- %s: peak %s dBFS, lufs %s, sum_cost %s, n_clipped %s, min_rise %s, audible %s, wrap %s"
          % (key, ly.get("peak_dbfs"), ly.get("lufs"), ly.get("sum_cost_db"), ly.get("n_clipped"),
             ly.get("min_rise_db"), ly.get("audible"), ly.get("wrap_s")))
        for l in ly["layers"]:
            print("     %-12s role %-5s off %6s dur %6s gain %5s pan %5s rise %6s in %7s span %7s "
                  "without %7s peak %6s wrapped %s" % (
                      l["name"], l["role"], l["offset_s"], l["dur_s"], l["gain_db"], l["pan"],
                      l["rise_db"], l["lufs_in"], l["lufs_span"], l["lufs_span_without"],
                      l["peak_out_dbfs"], l["wrapped"]))
        ref = ly.get("ref")
        if ref:
            print("   ref: in %s -> out %s dB spread, ref %s, gain max %s, limited %d, skipped %d" % (
                ref["spread_in_db"], ref["spread_out_db"], ref["ref_lufs"], ref["gain_max_db"],
                ref["n_limited"], ref["n_skipped"]))
            for t in ref["takes"]:
                print("     %-12s %8s -> %8s LUFS gain %7s peak_out %7s limited %s skipped %s" % (
                    t["name"], t["lufs_in"], t["lufs_out"], t["gain_db"], t["peak_out_dbfs"],
                    t["limited"], t["skipped"]))
    lv = st.get("level")
    if lv:
        print("-- level_flatten:", json.dumps({k: v for k, v in lv.items() if not isinstance(v, list)})[:200])
    lp = st.get("loop")
    if lp:
        print("-- loop:", json.dumps({k: v for k, v in lp.items() if not isinstance(v, list)})[:260])
    loud = st.get("loudness")
    if loud:
        print("-- loudness:", json.dumps({k: v for k, v in loud.items()
                                          if not isinstance(v, (list, dict))})[:300])
    for g in c.get("gates") or []:
        if not g["pass"]:
            print("   FAIL GATE %s\n        measured: %s\n        req: %s" % (
                g["name"], str(g["measured"])[:300], str(g["req"])[:200]))
