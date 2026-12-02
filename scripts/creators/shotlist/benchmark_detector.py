"""Reproducible, read-only-input benchmark; outputs must be NEW directories.

python benchmark_detector.py --root /path/to/cases --out /new/results \
    --previous /path/to/old/analyze_ref_shots.py CASE [CASE ...]
No GIF/HTML generation, publishing, network, or original video copies.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--previous', type=Path, required=True)
    p.add_argument('cases', nargs='+')
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    toolkit = Path(__file__).parent
    spec = importlib.util.spec_from_file_location('consumer', toolkit/'make_shot_gifs.py')
    consumer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(consumer)
    results = []
    for case in args.cases:
        source = args.root/case
        video = source/'input/referencia.mp4'
        protected = [video] + sorted((source/'shots').glob('*.json'))
        before = {str(f): digest(f) for f in protected}
        data = {}
        for name, script, flags in [('previous', args.previous, []),
                                     ('legacy', toolkit/'analyze_ref_shots.py', []),
                                     ('hybrid', toolkit/'analyze_ref_shots.py', ['--detector','hybrid'])]:
            target = args.out/case/name
            cmd = [sys.executable, str(script), str(video), str(target), '.10', *flags]
            start = time.monotonic()
            run = subprocess.run(cmd, capture_output=True, text=True)
            log = dict(command=cmd, seconds=time.monotonic()-start, returncode=run.returncode,
                       stdout=run.stdout, stderr=run.stderr)
            (args.out/f'{case}_{name}.log.json').write_text(json.dumps(log,indent=2))
            if run.returncode:
                raise RuntimeError(f'{name} failed: {run.stderr}')
            doc = json.loads((target/'intervals.json').read_text())
            data[name] = dict(raw=doc['n_intervals'],
                              consumer=len(consumer.merge_false_cuts(doc['intervals'])),
                              cuts=[it['start'] for it in doc['intervals'][1:]],
                              seconds=log['seconds'])
        old = json.loads((args.out/case/'previous/intervals.json').read_text())
        legacy = json.loads((args.out/case/'legacy/intervals.json').read_text())
        published = json.loads((source/'shots/intervals.json').read_text())
        assert old == legacy, 'legacy API/schema changed'
        assert old['intervals'] == published['intervals'], 'published baseline not reproduced'
        after = {str(f): digest(f) for f in protected}
        assert before == after, 'source changed during benchmark'
        row = dict(case=case, versions=data,
                   added=sorted(set(data['hybrid']['cuts'])-set(data['previous']['cuts'])),
                   removed=sorted(set(data['previous']['cuts'])-set(data['hybrid']['cuts'])),
                   source_sha256=before, originals_unchanged=True, legacy_exact=True)
        results.append(row)
        (args.out/'comparison.json').write_text(json.dumps(results,indent=2))
        print(json.dumps({k:v for k,v in row.items() if k != 'source_sha256'}), flush=True)
    versions = subprocess.run(['ffmpeg','-version'],capture_output=True,text=True,check=True).stdout
    (args.out/'environment.json').write_text(json.dumps({'python':sys.version,'ffmpeg':versions},indent=2))


if __name__ == '__main__':
    main()
