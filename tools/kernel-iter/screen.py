"""Two-stage screening rules over measure.py output (engine-agnostic).

Fast stage: eliminate only clear losers. A candidate is dropped when it is not byte-exact on any
fast visit, when it has too few stable visits, or when its median ratio vs the ABBA baseline is
above FAST_MAX_RATIO. The threshold is deliberately wide (default 2%): the fast stage may only
throw candidates away, never crown one.

Slow stage: a winner must be byte-exact on every visit, beat the baseline median, and beat it with
non-overlapping robust ranges (p10/p90) on at least SLOW_MIN_WINS visits. A passing candidate whose
paired sign fraction is near 0.5 is marked suspect and must be re-measured with a larger N.
"""
import argparse
import json
import sys

FAST_MAX_RATIO = 1.02
SLOW_MIN_WINS = 3
MIN_STABLE_VISITS = 3
SIGN_SUSPECT = 0.55


def fast_screen(agg, max_ratio=FAST_MAX_RATIO, min_stable=MIN_STABLE_VISITS):
    keep, drop = [], []
    for arm, v in agg.items():
        if not v.get("exact_all"):
            drop.append({"arm": arm, "proj": v.get("proj"), "why": "diff",
                         "detail": "%s visit(s) differ byte-wise" % v.get("n_diff")})
            continue
        if v.get("n_stable", 0) < min_stable:
            drop.append({"arm": arm, "proj": v.get("proj"), "why": "unstable",
                         "detail": "only %s stable visits" % v.get("n_stable")})
            continue
        fast_ratio = v.get("median_ratio_p10")
        if fast_ratio is None:
            fast_ratio = v.get("median_ratio")
        if fast_ratio is None or fast_ratio > max_ratio:
            drop.append({"arm": arm, "proj": v.get("proj"), "why": "slow",
                         "detail": "p10 ratio %s > %.3f" % (fast_ratio, max_ratio)})
            continue
        keep.append({"arm": arm, "proj": v.get("proj"),
                     "median_ratio": v.get("median_ratio"),
                     "median_ratio_p10": fast_ratio,
                     "median_us": v.get("median_us")})
    keep.sort(key=lambda x: x["median_ratio"])
    return keep, drop


def slow_verdict(agg, min_wins=SLOW_MIN_WINS, min_stable=MIN_STABLE_VISITS,
                 sign_suspect=SIGN_SUSPECT):
    passed, failed, leaning = [], [], []
    for arm, v in agg.items():
        reasons = []
        if not v.get("exact_all"):
            reasons.append("diff(%s)" % v.get("n_diff"))
        if v.get("n_stable", 0) < min_stable:
            reasons.append("unstable(%s)" % v.get("n_stable"))
        if v.get("median_ratio") is None or v["median_ratio"] >= 1.0:
            reasons.append("median_not_better(%s)" % v.get("median_ratio"))
        if v.get("n_robust_wins", 0) < min_wins:
            reasons.append("robust_wins(%s<%s)" % (v.get("n_robust_wins", 0), min_wins))
        if reasons:
            failed.append({"arm": arm, "proj": v.get("proj"), "why": ";".join(reasons),
                           "median_ratio": v.get("median_ratio"),
                           "wins": v.get("n_wins"),
                           "robust_wins": v.get("n_robust_wins", 0)})
            if (v.get("exact_all") and v.get("n_stable", 0) >= min_stable and
                    v.get("median_ratio") is not None and v["median_ratio"] < 1.0 and
                    v.get("n_robust_wins", 0) >= min_wins):
                leaning.append({"arm": arm, "proj": v.get("proj"),
                                "median_ratio": v.get("median_ratio"),
                                "median_us": v.get("median_us"),
                                "robust_wins": v.get("n_robust_wins"),
                                "n": v.get("n"),
                                "literal_wins": v.get("n_wins")})
        else:
            sign = v.get("sign_frac")
            entry = {"arm": arm, "proj": v.get("proj"),
                     "median_ratio": v.get("median_ratio"),
                     "median_us": v.get("median_us"),
                     "wins": v.get("n_wins"),
                     "robust_wins": v.get("n_robust_wins", 0),
                     "sign_frac": sign, "n": v.get("n"),
                     "exact_all": v.get("exact_all")}
            if sign is not None and sign < sign_suspect:
                entry["suspect"] = True
                leaning.append(dict(entry, why="sign_near_half"))
            else:
                passed.append(entry)
    passed.sort(key=lambda x: x["median_ratio"])
    leaning.sort(key=lambda x: x["median_ratio"])
    return passed, failed, leaning


def main():
    ap = argparse.ArgumentParser(description="Screen measure.py output")
    ap.add_argument("--input", required=True, help="measure.py output JSON")
    ap.add_argument("--stage", choices=["fast", "slow"], required=True)
    ap.add_argument("--max-ratio", type=float, default=FAST_MAX_RATIO)
    ap.add_argument("--min-wins", type=int, default=SLOW_MIN_WINS)
    ap.add_argument("--min-stable", type=int, default=MIN_STABLE_VISITS)
    ap.add_argument("--sign-suspect", type=float, default=SIGN_SUSPECT)
    args = ap.parse_args()
    with open(args.input, "r", encoding="utf-8") as f:
        data = json.load(f)
    agg = data.get("agg", {})
    if args.stage == "fast":
        keep, drop = fast_screen(agg, args.max_ratio, args.min_stable)
        out = {"stage": "fast", "keep": keep, "drop": drop}
    else:
        passed, failed, leaning = slow_verdict(agg, args.min_wins, args.min_stable,
                                               args.sign_suspect)
        out = {"stage": "slow", "passed": passed, "failed": failed, "leaning": leaning}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if (out.get("keep") or out.get("passed") or out.get("leaning")) else 0


if __name__ == "__main__":
    sys.exit(main())
