"""Opt-in conservative hybrid detector. No learned models or case-specific timings.

FFmpeg scene peaks remain the baseline. Add isolated, spatially broad subtle
cuts and conservative linear dissolves; replace peaks belonging to a measured
fade-to-black by ONE boundary at its luminance minimum. No duration-only merge.
NumPy is only required by hybrid. Times are decoded video PTS, not frame/fps.
"""
import json
import re
import subprocess


def checked(args):
    p = subprocess.run(args, capture_output=True, text=True, errors='replace')
    if p.returncode:
        raise RuntimeError(f'{args[0]} failed: {p.stderr[-2000:]}')
    return p


def legacy_cuts(video, threshold, ffmpeg):
    p = checked([ffmpeg, '-hide_banner', '-i', str(video), '-vf',
                 f"select='gt(scene,{float(threshold)})',showinfo", '-f', 'null', '-'])
    return sorted({round(float(m), 3) for m in re.findall(r'pts_time:([0-9.]+)', p.stderr)})


def decode(video, ffmpeg, ffprobe):
    import numpy as np
    import tempfile
    meta = json.loads(checked([ffprobe, '-v', 'error', '-show_entries',
                               'format=start_time,duration', '-of', 'json', str(video)]).stdout)
    if float(meta.get('format', {}).get('duration', 0)) > 300:
        raise ValueError('Hybrid supports at most 300 seconds / 10000 frames')
    timestamps = []
    # Enforce the bound while probing, not after loading arbitrary JSON into RAM.
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen([ffprobe, '-v', 'error', '-select_streams', 'v:0',
                               '-show_frames', '-show_entries', 'frame=best_effort_timestamp_time',
                               '-of', 'default=noprint_wrappers=1', str(video)], stdout=subprocess.PIPE,
                              stderr=errors, text=True) as p:
            try:
                for line in p.stdout:
                    if not line.startswith('best_effort_timestamp_time='):
                        continue
                    timestamps.append(float(line.partition('=')[2].strip()))
                    if len(timestamps) > 10000 or timestamps[-1]-timestamps[0] > 300:
                        raise ValueError('Hybrid supports at most 300 seconds / 10000 frames')
                p.wait()
                if p.returncode:
                    errors.seek(0)
                    raise RuntimeError(errors.read().decode(errors='replace')[-2000:])
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait()
    times = np.array(timestamps)
    if len(times) < 2 or np.any(np.diff(times) <= 0):
        raise ValueError('Hybrid requires at least two strictly increasing video PTS')
    # Match FFmpeg's default input timestamp origin and consumers' relative -ss.
    # format start_time also handles an audio stream that begins before video.
    times -= float(meta.get('format', {}).get('start_time', times[0]))
    p = subprocess.run([ffmpeg, '-v', 'error', '-threads', '1', '-i', str(video),
                        '-map', '0:v:0', '-vf', 'scale=72:128', '-vsync', '0',
                        '-threads', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                       capture_output=True)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors='replace')[-2000:])
    frames = np.frombuffer(p.stdout, np.uint8).reshape(-1, 128, 72, 3)
    if len(times) != len(frames):
        raise ValueError('PTS/frame count mismatch; refusing guessed timestamps')
    return times, frames


def detect_features(times, frames):
    """Return evidence events (time/start/end/kind/score), never target counts.

    Brightness uses the whole image. Supplemental content tests exclude the top
    fifth and narrow edges to reduce inset/title triggers (not a semantic mask).
    Fade support is measured by recovery to 95% of both local bright shoulders.
    Linear dissolves require stable endpoints, a monotonic blend and small model
    residual. Motion-heavy dissolves are intentionally left unresolved.
    """
    import numpy as np
    times = np.asarray(times, dtype=float)
    if len(times) != len(frames) or len(times) < 2 or np.any(np.diff(times) <= 0):
        raise ValueError('Invalid frame timestamps')
    lum = frames.mean(axis=(1, 2, 3)) / 255
    events = []
    dark = np.flatnonzero(lum < .10)
    groups = np.split(dark, np.flatnonzero(np.diff(dark) > 1) + 1)
    for group in groups:
        if not len(group):
            continue
        lo, hi = int(group[0]), int(group[-1])
        center = int(group[np.argmin(lum[group])])
        left = int(np.searchsorted(times, times[lo] - .65))
        right = min(len(times) - 1, int(np.searchsorted(times, times[hi] + .65)))
        if left == lo or right == hi or times[hi] - times[lo] > .8:
            continue
        pre = left + int(np.argmax(lum[left:lo]))
        post = hi + 1 + int(np.argmax(lum[hi+1:right+1]))
        floor = lum[center]
        if floor > .04 or min(lum[pre], lum[post]) < max(.18, floor * 4):
            continue
        # A local black object/title cannot satisfy full-frame darkness.
        if (frames[center].mean(axis=2) < 32).mean() < .90:
            continue
        start, end = center, center
        while start > pre and lum[start] < .95 * lum[pre]:
            start -= 1
        while end < post and lum[end] < .95 * lum[post]:
            end += 1
        if min(times[center]-times[start], times[end]-times[center]) < .06:
            continue  # reject single-frame black flashes
        a = frames[start, 25:119, 7:65].astype(np.float32)/255
        b = frames[end, 25:119, 7:65].astype(np.float32)/255
        change = float(np.abs(a/(a.mean()+.01)-b/(b.mean()+.01)).mean())
        if change < .12:
            continue  # mere global dimming/recovery of the same view is not evidence
        events.append(dict(time=float(times[center]), start=float(times[start]),
                           end=float(times[end]), kind='fade_black', score=float(1-floor),
                           normalized_endpoint_change=change))

    def content(i):
        return frames[i, 25:119, 7:65].astype(np.float32) / 255

    delta = np.array([0.] + [float(np.abs(content(i)-content(i-1)).mean())
                             for i in range(1, len(frames))])
    for i in range(5, len(frames)-5):
        bg = max(.003, float(np.median(np.r_[delta[i-4:i], delta[i+1:i+5]])))
        coverage = float((np.abs(content(i)-content(i-1)).mean(axis=2) > .06).mean())
        if delta[i] > .035 and delta[i] > 3 * bg and coverage > .35:
            events.append(dict(time=float(times[i]), start=float(times[i]),
                               end=float(times[i]), kind='subtle_cut', score=float(delta[i]/bg)))

    candidates = []
    for i in range(len(frames)):
        l = int(np.searchsorted(times, times[i]-.30))
        r = int(np.searchsorted(times, times[i]+.30))
        pl = int(np.searchsorted(times, times[i]-.40))
        pr = int(np.searchsorted(times, times[i]+.40))
        if pl == 0 or pr >= len(frames) or l >= i or r <= i:
            continue
        a, b, mid = content(l), content(r), content(i)
        v = b-a
        sep = float(np.abs(v).mean())
        if sep < .075:
            continue
        alpha = float(np.sum((mid-a)*v) / (np.sum(v*v)+1e-9))
        residual = float(np.abs(mid-(a+alpha*v)).mean())
        stable = max(float(np.abs(content(pl)-a).mean()), float(np.abs(content(pr)-b).mean()))
        if not (.2 < alpha < .8 and residual < .035 and residual/sep < .28 and stable < .045):
            continue
        # At least three distinct blend phases, not an abrupt jump or flash.
        phases = [float(np.sum((content(j)-a)*v)/(np.sum(v*v)+1e-9))
                  for j in [l, (l+i)//2, i, (i+r)//2, r]]
        if not (all(y >= x-.03 for x, y in zip(phases, phases[1:]))
                and .05 < phases[1] < phases[2] < phases[3] < .95):
            continue
        candidates.append(dict(time=float(times[i]), start=float(times[l]),
                               end=float(times[r]), kind='dissolve', score=1-residual/sep))
    # Suppress only overlapping modeled dissolves, never arbitrary short shots.
    for event in sorted(candidates, key=lambda e: e['score'], reverse=True):
        if not any(event['start'] <= e['end'] and e['start'] <= event['end'] for e in events):
            events.append(event)
    return sorted(events, key=lambda e: e['time'])


def hybrid_cuts(video, threshold, ffmpeg, ffprobe):
    times, frames = decode(video, ffmpeg, ffprobe)
    old = legacy_cuts(video, threshold, ffmpeg)
    # Adjacent scene peaks can bracket ONE partially blended decoded frame.
    # Collapse only with a measured endpoint-mixture fit, never by duration alone.
    import numpy as np
    retained, blends = [], []
    for t in old:
        if retained:
            first = retained[-1]
            lo = int(np.argmin(np.abs(times-first)))
            hi = int(np.argmin(np.abs(times-t)))
            if lo > 0 and hi == lo+1:
                a = frames[lo-1].astype(np.float32)/255
                b = frames[hi].astype(np.float32)/255
                mid = frames[lo].astype(np.float32)/255
                v = b-a
                sep = float(np.abs(v).mean())
                alpha = float(np.sum((mid-a)*v)/(np.sum(v*v)+1e-9))
                residual = float(np.abs(mid-(a+alpha*v)).mean())
                if sep > .075 and .1 < alpha < .95 and residual < .1 and residual/sep < .4:
                    blends.append(dict(time=first, removed=t, kind='adjacent_blend',
                                       alpha=alpha, residual=residual))
                    continue
        retained.append(t)
    events = detect_features(times, frames)
    transitions = [e for e in events if e['kind'] in ('fade_black', 'dissolve')]
    result = [t for t in retained if not any(e['start'] <= t <= e['end'] for e in transitions)]
    for event in events:
        t = round(event['time'], 3)
        if event['kind'] == 'subtle_cut':
            if any(b['time'] <= t <= b['removed'] for b in blends):
                continue
            if any(e['start'] <= t <= e['end'] for e in transitions):
                continue
            if any(abs(x-t) < .001 for x in result):
                continue
        result.append(t)
    return sorted(set(result)), {'version': 1, 'events': events, 'adjacent_blends': blends, 'legacy_cuts': old,
                                 'policy': 'preserve_short; no duration-only merge'}
