"""Command-line test: python phase1_pipeline.py --audio note.m4a  (or --text "...")"""
import argparse                                   # read command-line options
import json                                       # pretty-print the result
import os                                         # file extension

import core                                       # shared order logic


def main():
    parser = argparse.ArgumentParser(description="OrderBol command line")
    group = parser.add_mutually_exclusive_group(required=True)    # one of the two is needed
    group.add_argument("--audio", help="path to a voice note")
    group.add_argument("--text", help="order text, without audio")
    args = parser.parse_args()

    client, catalog = core.get_client(), core.load_catalog()
    if args.audio:
        with open(args.audio, "rb") as f:                         # read the file
            samples = core.decode_audio(f.read(), os.path.splitext(args.audio)[1].lower())
        text = core.transcribe(client, samples, catalog)
    else:
        text = args.text
    print(json.dumps(core.extract_order(client, text, catalog), indent=2, ensure_ascii=False))


if __name__ == "__main__":                        # run only when executed directly
    main()
