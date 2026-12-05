"""Command line:
  python -m gp run      [--db PATH] [--sources PATH]   cleanup, fetch, cluster, classify, rank
  python -m gp init | cleanup | cluster | classify | rank [--db PATH]
  python -m gp pairs    --out pairs.csv [--db PATH]     50 headline pairs to label
  python -m gp calibrate pairs.csv                      precision/recall per threshold
  python -m gp summary  [--db PATH] [--limit N]         Markdown dashboard report
  python -m gp export   [--db PATH] [--out PATH]        JSON data for web dashboard
"""
import argparse
import sys

from .calibrate import best, evaluate_file, export_pairs
from .classify import classify
from .cluster import THRESHOLD, cluster
from .db import cleanup, connect, init_db, vacuum
from .export import export_json
from .fetch import fetch_all, load_sources
from .rank import rank
from .summary import build_summary


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="gp")
    p.add_argument(
        "command",
        choices=[
            "run", "init", "cleanup", "cluster", "classify",
            "rank", "pairs", "calibrate", "summary", "export",
        ],
    )
    p.add_argument("file", nargs="?", help="labelled CSV for calibrate")
    p.add_argument("--db", default="data/global_pulse.db")
    p.add_argument("--sources", default="sources.json")
    p.add_argument("--out", default=None)
    p.add_argument("--threshold", type=float, default=THRESHOLD)
    p.add_argument("--limit", type=int, default=None)
    args = p.parse_args(argv)

    if args.command == "calibrate":
        results, n = evaluate_file(args.file)
        print(f"labelled pairs: {n}")
        print("threshold  tp  fp  fn  precision  recall  f1")
        for r in results:
            print(f"{r['threshold']:>9}  {r['tp']:>2}  {r['fp']:>2}  {r['fn']:>2}"
                  f"  {r['precision']:>9}  {r['recall']:>6}  {r['f1']}")
        print("best:", best(results))
        return 0

    conn = connect(args.db)
    init_db(conn)
    if args.command == "summary":
        print(build_summary(conn, limit=args.limit or 15))
        conn.close()
        return 0
    if args.command == "export":
        out_path = args.out or "docs/data.json"
        res = export_json(
            conn,
            out_path=out_path,
            sources_path=args.sources,
            limit_per_lang=args.limit or 100,
        )
        print("exported:", res, "->", out_path)
        conn.close()
        return 0
    if args.command in ("run", "cleanup"):
        print("deleted:", cleanup(conn))
    if args.command == "run":
        for sid, status in fetch_all(conn, load_sources(args.sources)).items():
            print(f"{sid}: {status}")
    if args.command in ("run", "cluster"):
        print("clustered:", cluster(conn, threshold=args.threshold))
    if args.command in ("run", "cluster", "classify"):
        print("classified:", classify(conn))
    if args.command in ("run", "rank"):
        print("ranked:", rank(conn, sources=args.sources))
    if args.command == "pairs":
        out_path = args.out or "pairs.csv"
        print("pairs written:", export_pairs(conn, out_path), "->", out_path)
    vacuum(conn)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())