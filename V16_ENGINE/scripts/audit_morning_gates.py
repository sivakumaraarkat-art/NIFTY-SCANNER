"""Offline audit: --log PATH [--start 09:15:00 --end 15:20:00].
Uses production base gates; does not simulate trades or downstream gates.
"""
import argparse
import ast
from collections import Counter
from datetime import datetime
from pathlib import Path
import re


def load_gate_functions(path):
    names = {'normalize_bias', 'normalize_label', 'parse_float',
             'extract_price_from_line', 'parse_stage9_block',
             'evaluate_pcr_support', 'evaluate_entry_gate'}
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    if names - {n.name for n in nodes}:
        raise ValueError('Production script is missing required gate functions')
    namespace = {'re': re}
    # Only pure functions; never import the broker application or credentials.
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)
    return namespace


def iter_reports(text):
    for block in text.split('STAGE 9 - MARKET INFORMATION REPORT')[1:]:
        match = re.match(r'\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', block)
        if match and 'CURRENT STAGE 9' in block:
            yield match.group(1), block.split('CURRENT STAGE 9', 1)[0].splitlines()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', required=True, type=Path)
    parser.add_argument('--start', default='09:15:00')
    parser.add_argument('--end', default='15:20:00')
    parser.add_argument('--script', type=Path, default=Path(__file__).resolve().with_name(
        'NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py'))
    args = parser.parse_args()
    try:
        start = datetime.strptime(args.start, '%H:%M:%S').time()
        end = datetime.strptime(args.end, '%H:%M:%S').time()
        if start >= end:
            parser.error('--start must precede --end')
        functions = load_gate_functions(args.script)
        text = args.log.read_text(encoding='utf-8-sig', errors='replace')
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    counts = Counter()
    for timestamp, lines in iter_reports(text):
        when = datetime.strptime(timestamp, '%Y-%m-%d %H:%M:%S')
        if not start <= when.time() < end:
            continue
        report = functions['parse_stage9_block'](lines)
        allowed, reason = functions['evaluate_entry_gate'](report)
        counts[reason] += 1
        print(f'{timestamp} | BASE_GATE={allowed} | {reason} | '
              f'BIAS={report["aggregated_bias"]} | CONFIDENCE={report["confidence"]} | PCR={report["pcr"]}')
    print(f'Reports audited: {sum(counts.values())}')
    for reason, count in counts.most_common():
        print(f'  {reason}: {count}')
    print('Base gate only: passes are not trade signals or simulated trades.')


if __name__ == '__main__':
    main()
