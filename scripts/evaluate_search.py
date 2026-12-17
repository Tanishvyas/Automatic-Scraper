"""Measure how well search ranks tenders, keyword search against smart search.

You judge a few queries once, then rerun this after any change to search.py,
semantic.py or the embedding model to see whether ranking got better.

1. List candidates for a query and note which tender IDs really match it:
       python scripts/evaluate_search.py --show "solar street lights"
2. Write the judgments to a JSON file (see docs/evaluation/search_queries.example.json):
       [{"query": "solar street lights", "relevant": ["2026_ABC_123_1", ...]}, ...]
3. Score both search modes:
       python scripts/evaluate_search.py docs/evaluation/search_queries.json

Reads the tenders from the database in .env, the same table the dashboard uses.
"""

import argparse
import json
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

from tender_scraper import semantic  # noqa: E402
from tender_scraper.config import DB_CONFIG  # noqa: E402
from tender_scraper.evaluation import search_scores  # noqa: E402
from tender_scraper.search import filter_tenders  # noqa: E402


def load_tenders():
    pwd = f":{urllib.parse.quote(DB_CONFIG['password'])}" if DB_CONFIG["password"] else ""
    uri = (f"postgresql+psycopg2://{urllib.parse.quote(DB_CONFIG['user'])}{pwd}"
           f"@{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['dbname']}")
    return pd.read_sql("SELECT * FROM tenders", create_engine(uri))


def ranked_ids(df, query, smart, strictness):
    embedding = semantic.embed_texts([query], is_query=True)[0] if smart else None
    out = filter_tenders(df, query, smart=smart, query_embedding=embedding, strictness=strictness)
    return [str(t) for t in out["tender_id"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("judgments", nargs="?", help="JSON file of queries and relevant tender IDs")
    parser.add_argument("--show", metavar="QUERY", help="print the top results for a query, to judge them")
    parser.add_argument("-k", type=int, default=10, help="cut-off for precision, recall and nDCG (default 10)")
    parser.add_argument("--strictness", type=float, default=0.55, help="smart search similarity floor")
    parser.add_argument("--json", help="also write the results to this file")
    args = parser.parse_args()

    df = load_tenders()
    smart_ok = semantic.embeddings_available() and "embedding" in df and df["embedding"].notna().any()

    if args.show:
        out = filter_tenders(df, args.show, smart=False)
        print("Keyword search:")
        for _, row in out.head(20).iterrows():
            print(f"  {row['tender_id']}  {str(row.get('title'))[:100]}")
        if smart_ok:
            ids = ranked_ids(df, args.show, True, args.strictness)[:20]
            titles = df.set_index(df["tender_id"].astype(str))["title"]
            print("Smart search:")
            for tid in ids:
                print(f"  {tid}  {str(titles.get(tid))[:100]}")
        return

    if not args.judgments:
        parser.error("give a judgments file, or --show QUERY")
    with open(args.judgments) as f:
        judged = json.load(f)

    results = {}
    modes = [("keyword", False)] + ([("smart", True)] if smart_ok else [])
    for name, smart in modes:
        runs = [(ranked_ids(df, j["query"], smart, args.strictness), set(map(str, j["relevant"])))
                for j in judged]
        results[name] = search_scores(runs, args.k)

    if not smart_ok:
        print("Smart search is not available (no embeddings yet), so only keyword search is scored.")
    for name, scores in results.items():
        print(f"{name:8s} " + "  ".join(
            f"{key} {value:.3f}" if isinstance(value, float) else f"{key} {value}"
            for key, value in scores.items()))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(results, f, indent=2)


if __name__ == "__main__":
    main()
