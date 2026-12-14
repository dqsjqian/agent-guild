"""Reproducible local retrieval fixture; optional trusted baseline CLI on the same corpus."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from ag_search import search, compact

# One gold document per query. Include exact, heading+body, reordered,
# mixed-language and conversational queries, not an industry benchmark.
CASES = [
    ('build', 'Orchid build', 'Package artifacts with the release checksum.',
     ['release checksum', 'Orchid checksum', 'checksum artifacts']),
    ('db', 'Storage policy', 'Use a temporary database for integration tests.',
     ['temporary database', 'storage integration', 'tests temporary']),
    ('design', '配色规则', '图表首选松石色，打印版用灰度。',
     ['松石色', '配色打印版', '打印版图表']),
    ('train', '出差约定', '夜间优先选择卧铺，保留原始车票。',
     ['原始车票', '出差夜间', '夜间的车票怎么处理']),
    ('ops', 'Atlas 发布', '回滚前需保留快照，通知值班同学。',
     ['保留快照', 'Atlas 回滚', '快照 回滚']),
    ('review', '验收模板', '交付说明包含截图和验证结果。',
     ['验证结果', '验收截图', '截图 交付说明']),
    ('time', 'Timezone defaults', 'Calendar exports use UTC timestamps.',
     ['UTC timestamps', 'timezone exports', 'exports calendar']),
    ('service', 'API naming', 'Prefix public methods with the product name.',
     ['public methods', 'API prefix', 'methods prefix']),
    ('client', '客户端设置', '开启离线模式可以本地保存草稿。',
     ['离线模式', '客户端 草稿', '保存草稿如何开启']),
    ('runner', 'CI jobs', 'Cache compiler downloads between builds.',
     ['compiler downloads', 'CI compiler', 'builds cache']),
]


def measure(root, script=None):
    ranks = []
    elapsed = []
    sizes = []
    env = dict(os.environ, AGENT_GUILD_DIR=str(root), PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
    for key, _, _, queries in CASES:
        for query in queries:
            start = time.perf_counter()
            if script:
                proc = subprocess.run([sys.executable, str(script), 'recall', query, '--limit', '5'],
                                      capture_output=True, text=True, encoding='utf-8', env=env, timeout=10)
                if proc.returncode not in (0, 1) or (proc.returncode == 1 and 'no matches' not in proc.stdout):
                    raise RuntimeError(proc.stderr or 'No valid baseline output')
                payload = proc.stdout
                docs = [Path(p).stem for p in re.findall(r'^(.*?\.md):\d+:', payload, re.M)]
            else:
                reply = search(root, query, limit=5)
                docs = [Path(x['path']).stem for x in reply['hits']]
                payload = compact(reply)
            elapsed.append((time.perf_counter() - start) * 1000)
            sizes.append(len(payload.encode()))
            ranks.append(docs.index(key) + 1 if key in docs else 0)
    return {'queries': len(ranks), 'top1': ranks.count(1), 'top5': sum(bool(r) for r in ranks),
            'mrr': round(sum(1/r for r in ranks if r)/len(ranks), 4), 'max_bytes': max(sizes),
            'p95_in_process_ms' if not script else 'p95_with_startup_ms': round(sorted(elapsed)[28], 2)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', type=Path, help='optional path to a reviewed v4.1 CLI')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        shared = root / 'memory' / 'shared'
        shared.mkdir(parents=True)
        for key, title, text, _ in CASES:
            (shared / (key + '.md')).write_text(f'# {title}\n\n{text}\n', encoding='utf-8')
        for i in range(50):
            (shared / f'a{i}.md').write_text(f'# Notes {i}\n\nStorage for local builds and downloads {i}.\n'
                                              f'\n图表和客户端的日常检查 {i}。\n', encoding='utf-8')
        current = measure(root)
        print(json.dumps({'documents': 60, 'ranked': current,
                          'baseline': measure(root, args.baseline) if args.baseline else None}))
        if current['top1'] < 24 or current['top5'] < 27 or current['max_bytes'] > 2400:
            raise SystemExit('Retrieval regression')


if __name__ == '__main__':
    main()
