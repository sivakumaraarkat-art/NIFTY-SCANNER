"""Reject an engine deployment that changes anything beyond known capture hooks."""
import ast
import sys
from pathlib import Path


HOOKS = [
    'from replay_capture import start_capture',
    'capture = start_capture(kite_client, paper, args, __file__, lambda: NFO_INSTRUMENT_CACHE, is_market_hours)',
    'kite_client = capture.broker',
    'capture.spot_sample(nifty_ltp, current_now)',
    'capture.report(report, stage8_output_buffer, "input")',
    'capture.report(report, stage8_output_buffer, "complete")',
    'capture.close()',
    'parser.add_argument("--disable-replay-capture", action="store_true", help="Disable observational market capture; strategy rules are unaffected.")',
]
ALLOWED = {ast.dump(ast.parse(source).body[0]) for source in HOOKS}


class WithoutCapture(ast.NodeTransformer):
    def visit(self, node):
        if isinstance(node, ast.stmt) and ast.dump(node) in ALLOWED:
            return None
        return super().visit(node)


def normalized(path):
    tree = ast.parse(Path(path).read_text(encoding='utf-8-sig'))
    return ast.dump(WithoutCapture().visit(tree))


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('Usage: check_capture_deployment.py EXISTING_ENGINE STAGED_ENGINE')
    if normalized(sys.argv[1]) != normalized(sys.argv[2]):
        raise SystemExit('STOP: engine differences extend beyond logging hooks. Nothing deployed. Preserve the VM engine and reconcile these differences first.')
    print('PASS: engine code matches apart from known logging hooks.')
