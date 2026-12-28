"""Command-line pipeline for quick OrderBol tests."""
import argparse
import json
import core


def main():
    parser = argparse.ArgumentParser(description="Test OrderBol from the command line.")
    parser.add_argument("--text", required=True, help="Retailer order text (any supported language)")
    parser.add_argument("--lang", default="hi-IN", help="Language code (hi-IN, ta-IN, kn-IN, mr-IN, en-IN)")
    args = parser.parse_args()

    catalog = core.load_catalog()
    client = core.get_client()
    result = core.extract_order(client, args.text, catalog)
    lines, rows, questions, unmatched = core.review(result, catalog, {}, {})
    script = core.readback_script(rows, questions, args.lang)

    print(json.dumps({
        "english_translation": result.get("english_translation", ""),
        "lines": lines,
        "estimated_total_rs": core.priced_total(rows),
        "unmatched": unmatched,
        "readback_script": script,
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
