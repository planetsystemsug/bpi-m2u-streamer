"""DSP helpers for the streamer: REW filter import, filter maths, CamillaDSP config, test signals.

Pure Python 3 standard library, no numpy, so it runs on the box as it is and can be
unit-tested on any machine (see tests/test_streamer_dsp.py).

Filters are kept as small dicts:
  {"type": "PK", "fc": 45.0, "gain": -6.5, "q": 4.2, "on": True}
Types (Equalizer APO / REW names):
  PK peaking, LS/HS shelf (q or slope in dB/oct, or neither: Q 0.707),
  LS1/HS1 first-order shelf ("LS 6dB"), LP/HP second order (Q, default 0.707),
  LP1/HP1 first order, NO notch, BP band pass, AP all pass.
"""
import cmath
import json
import math
import os
import random
import re
import socket
import struct
import base64
import wave

MAX_FILTERS = 32            # per channel
FC_MIN, FC_MAX = 10.0, 24000.0
GAIN_MIN, GAIN_MAX = -30.0, 15.0
Q_MIN, Q_MAX = 0.05, 40.0
DEFAULT_Q = 1 / math.sqrt(2)

# caps Eq10 band centres, used by the user EQ (graphic, 10 bands) on the CamillaDSP backend
EQ10_CENTRES = [31.25, 62.5, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
EQ10_Q = math.sqrt(2)       # one octave wide

TYPES = ('PK', 'LS', 'HS', 'LS1', 'HS1', 'LP', 'HP', 'LP1', 'HP1', 'NO', 'BP', 'AP')
GAIN_TYPES = ('PK', 'LS', 'HS', 'LS1', 'HS1')

# Equalizer APO / REW type token -> our type
_TYPE_MAP = {
    'PK': 'PK', 'PEQ': 'PK', 'PEAK': 'PK', 'PEAKING': 'PK', 'MODAL': 'PK',
    'LS': 'LS', 'LSC': 'LS', 'LSQ': 'LS', 'LOWSHELF': 'LS',
    'HS': 'HS', 'HSC': 'HS', 'HSQ': 'HS', 'HIGHSHELF': 'HS',
    'LP': 'LP', 'LPQ': 'LP', 'LOWPASS': 'LP', 'LP1': 'LP1', 'LPFO': 'LP1', 'LOWPASSFO': 'LP1',
    'HP': 'HP', 'HPQ': 'HP', 'HIGHPASS': 'HP', 'HP1': 'HP1', 'HPFO': 'HP1', 'HIGHPASSFO': 'HP1',
    'LOWSHELFFO': 'LS1', 'HIGHSHELFFO': 'HS1',
    'NO': 'NO', 'NOTCH': 'NO', 'BP': 'BP', 'BANDPASS': 'BP', 'AP': 'AP', 'ALLPASS': 'AP',
}


class ParseError(ValueError):
    pass


# --- REW / Equalizer APO text import -------------------------------------------

def _num(s):
    """'45', '45.0', '45,0', '-6,5' -> float (REW writes decimal commas in some locales)."""
    return float(s.replace(',', '.'))


_NUM = r'[-+]?\d+(?:[.,]\d+)?'


def bw_to_q(bw):
    """Bandwidth in octaves -> Q."""
    p = 2 ** bw
    return math.sqrt(p) / (p - 1)


def _parse_filter_line(rest, lineno, warnings):
    """rest = 'ON PK Fc 45 Hz Gain -6.5 dB Q 4.2'. Returns a filter dict or None."""
    m = re.match(r'(ON|OFF)\b\s*(.*)$', rest, re.I)
    if not m:
        warnings.append(f'line {lineno}: no ON/OFF, skipped')
        return None
    on = m.group(1).upper() == 'ON'
    body = m.group(2).strip()
    if not body or re.match(r'none\b', body, re.I):
        return None                                     # empty REW slot
    # type token(s) run up to "Fc"
    tm = re.match(r'([A-Za-z0-9]+)\s*(?:(' + _NUM + r')\s*dB)?\s*(.*)$', body)
    if not tm:
        warnings.append(f'line {lineno}: cannot read the filter type, skipped')
        return None
    tok, slope_txt, params = tm.group(1).upper(), tm.group(2), tm.group(3)
    # "LS 6dB" may also be written "LS6dB" in some tools
    m6 = re.fullmatch(r'(LS|HS|LSC|HSC)(6|12)DB', tok)
    if m6:
        tok, slope_txt = m6.group(1), m6.group(2)
    if tok not in _TYPE_MAP:
        warnings.append(f'line {lineno}: filter type "{tok}" is not supported, skipped')
        return None
    ftype = _TYPE_MAP[tok]
    f = {'type': ftype, 'on': on}
    fc = re.search(r'\bFc\s*(' + _NUM + r')\s*(k?Hz)?', params, re.I)
    if not fc:
        warnings.append(f'line {lineno}: no Fc, skipped')
        return None
    f['fc'] = _num(fc.group(1)) * (1000 if (fc.group(2) or '').lower() == 'khz' else 1)
    g = re.search(r'\bGain\s*(' + _NUM + r')\s*(?:dB)?', params, re.I)
    q = re.search(r'\bQ\s*(' + _NUM + r')', params, re.I)
    bw = re.search(r'\bBW\s*(?:Oct\s*)?(' + _NUM + r')\s*(?:oct)?', params, re.I)
    if ftype in GAIN_TYPES:
        if not g:
            warnings.append(f'line {lineno}: {tok} without Gain, skipped')
            return None
        f['gain'] = _num(g.group(1))
    if q:
        f['q'] = _num(q.group(1))
    elif bw and ftype in ('PK', 'NO', 'BP', 'AP'):
        f['q'] = round(bw_to_q(_num(bw.group(1))), 4)
    if ftype in ('LS', 'HS') and slope_txt and 'q' not in f:
        s = _num(slope_txt)
        if tok in ('LS', 'HS') and s == 6:
            f['type'] = ftype + '1'                       # REW "LS 6dB" is first order
        else:
            f['slope'] = s
    if f['type'] == 'PK' and 'q' not in f:
        if tok == 'MODAL':
            warnings.append(f'line {lineno}: Modal filter without Q, skipped (export as PK instead)')
        else:
            warnings.append(f'line {lineno}: PK without Q, skipped')
        return None
    if f['type'] in ('NO', 'BP', 'AP') and 'q' not in f:
        f['q'] = DEFAULT_Q if f['type'] != 'NO' else 30.0
    return check_filter(f, lineno, warnings)


def check_filter(f, where, warnings):
    """Range checks; returns a cleaned copy or None (with a warning)."""
    if f.get('type') not in TYPES:
        warnings.append(f'{where}: unknown type, skipped')
        return None
    out = {'type': f['type'], 'on': bool(f.get('on', True))}
    try:
        out['fc'] = round(float(f['fc']), 2)
        if f['type'] in GAIN_TYPES:
            out['gain'] = round(float(f['gain']), 2)
        if f.get('q') is not None:
            out['q'] = round(float(f['q']), 4)
        if f.get('slope') is not None and f['type'] in ('LS', 'HS'):
            out['slope'] = round(float(f['slope']), 2)
    except (KeyError, TypeError, ValueError):
        warnings.append(f'{where}: bad numbers, skipped')
        return None
    if not FC_MIN <= out['fc'] <= FC_MAX:
        warnings.append(f'{where}: Fc {out["fc"]} Hz is outside {FC_MIN:g}-{FC_MAX:g} Hz, skipped')
        return None
    if 'gain' in out and not GAIN_MIN <= out['gain'] <= GAIN_MAX:
        warnings.append(f'{where}: gain {out["gain"]} dB is outside {GAIN_MIN:g}..+{GAIN_MAX:g} dB, skipped')
        return None
    if 'q' in out and not Q_MIN <= out['q'] <= Q_MAX:
        warnings.append(f'{where}: Q {out["q"]} is outside {Q_MIN:g}-{Q_MAX:g}, skipped')
        return None
    if 'slope' in out and not 0 < abs(out['slope']) <= 12:
        warnings.append(f'{where}: shelf slope {out["slope"]} dB/oct is outside 0-12, skipped')
        return None
    return out


def _channels_of(spec):
    """'Channel: L' argument -> set of 'left'/'right'."""
    names = set()
    for t in re.split(r'[\s,]+', spec.strip().upper()):
        if t in ('ALL', '*', 'BOTH'):
            names |= {'left', 'right'}
        elif t in ('L', 'LEFT', '1', 'FL'):
            names.add('left')
        elif t in ('R', 'RIGHT', '2', 'FR'):
            names.add('right')
    return names


def parse_rew(text):
    """Parse a REW filter export (Equalizer APO or Generic text, or REW's CamillaDSP YAML).

    Returns {"left": [...], "right": [...], "per_channel": bool, "preamp_db": float|None,
             "warnings": [...]}. Raises ParseError when nothing usable is found.
    """
    if not isinstance(text, str):
        raise ParseError('No text.')
    if len(text) > 200000:
        raise ParseError('The file is too large for a filter list.')
    if re.search(r'^\s*type:\s*["\']?Biquad\b', text, re.M):
        return _parse_camilla_yaml(text)
    warnings = []
    left, right = [], []
    cur = {'left', 'right'}
    saw_channel = False
    preamp = None
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        m = re.match(r'Preamp\s*:\s*(' + _NUM + r')\s*dB', line, re.I)
        if m:
            preamp = _num(m.group(1))
            continue
        m = re.match(r'Channel\s*:\s*(.*)$', line, re.I)
        if m:
            chans = _channels_of(m.group(1))
            if not chans:
                warnings.append(f'line {lineno}: channel "{m.group(1).strip()}" ignored (only L and R exist)')
                cur = set()
            else:
                cur = chans
            saw_channel = True
            continue
        m = re.match(r'Filter\s*\d*\s*:\s*(.*)$', line, re.I)
        if not m:
            continue                                  # headers, notes, dates
        f = _parse_filter_line(m.group(1), lineno, warnings)
        if f is None:
            continue
        if 'left' in cur:
            left.append(dict(f))
        if 'right' in cur:
            right.append(dict(f))
    return _finish(left, right, preamp, warnings, saw_channel)


def _finish(left, right, preamp, warnings, saw_channel=True):
    for name, lst in (('left', left), ('right', right)):
        if len(lst) > MAX_FILTERS:
            warnings.append(f'{name}: only the first {MAX_FILTERS} filters are used')
            del lst[MAX_FILTERS:]
    if not left and not right:
        raise ParseError('No filters found. Export from REW with "Export filter settings as text" '
                         '(Equalizer APO or Generic) and paste the whole file.')
    return {'left': left, 'right': right, 'per_channel': left != right,
            'preamp_db': preamp, 'warnings': warnings}


_YAML_TYPE = {'Peaking': 'PK', 'Lowshelf': 'LS', 'Highshelf': 'HS', 'LowshelfFO': 'LS1',
              'HighshelfFO': 'HS1', 'Lowpass': 'LP', 'Highpass': 'HP', 'LowpassFO': 'LP1',
              'HighpassFO': 'HP1', 'Notch': 'NO', 'Bandpass': 'BP', 'Allpass': 'AP'}


def _parse_camilla_yaml(text):
    """The subset REW writes ("Save filter settings to YAML file"): Biquad filters only.
    Pipeline steps with channels [0] / [1] are honoured; otherwise all filters go to both."""
    warnings = []
    filters, order = {}, []
    name = None
    in_params = False
    section = None
    steps = []
    step = None
    step_ind = None
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].rstrip()
        if not line.strip():
            continue
        ind = len(line) - len(line.lstrip())
        s = line.strip()
        if ind == 0:
            section = s.rstrip(':')
            name, in_params = None, False
            continue
        if section == 'filters':
            if ind == 2 and s.endswith(':'):
                name = s[:-1].strip().strip('"\'')
                filters[name] = {}
                order.append(name)
                in_params = False
            elif name and s == 'parameters:':
                in_params = True
            elif name and ':' in s:
                k, v = [x.strip().strip('"\'') for x in s.split(':', 1)]
                if in_params and ind >= 6:
                    filters[name]['p_' + k] = v
                elif ind == 4:
                    filters[name][k] = v
                    in_params = False
        elif section == 'pipeline':
            if s.startswith('- ') and (step_ind is None or ind == step_ind):
                step_ind = ind
                step = {'names': []}
                steps.append(step)
                s = s[2:].strip()
            if step is None:
                continue
            if s.startswith('- '):
                step['names'].append(s[2:].strip().strip('"\''))
            elif ':' in s:
                k, v = [x.strip() for x in s.split(':', 1)]
                if k == 'channels' or k == 'channel':
                    step['channels'] = [int(x) for x in re.findall(r'\d+', v)]
                elif k == 'names' and v.startswith('['):
                    step['names'] += [x.strip().strip('"\'') for x in v.strip('[]').split(',') if x.strip()]
    parsed = {}
    for n in order:
        d = filters[n]
        if d.get('type') != 'Biquad':
            warnings.append(f'{n}: type {d.get("type")} is not supported, skipped')
            continue
        t = _YAML_TYPE.get(d.get('p_type', ''))
        if not t:
            warnings.append(f'{n}: biquad type {d.get("p_type")} is not supported, skipped')
            continue
        f = {'type': t, 'on': True}
        try:
            f['fc'] = float(d['p_freq'])
            if t in GAIN_TYPES:
                f['gain'] = float(d['p_gain'])
            if 'p_q' in d:
                f['q'] = float(d['p_q'])
            elif 'p_bandwidth' in d:
                f['q'] = bw_to_q(float(d['p_bandwidth']))
            if 'p_slope' in d:
                f['slope'] = float(d['p_slope'])
        except (KeyError, ValueError):
            warnings.append(f'{n}: missing or bad parameters, skipped')
            continue
        if t == 'PK' and 'q' not in f:
            warnings.append(f'{n}: peaking filter without q, skipped')
            continue
        f = check_filter(f, n, warnings)
        if f:
            parsed[n] = f
    left, right = [], []
    used = False
    for st in steps:
        names = [x for x in st['names'] if x in parsed]
        if not names:
            continue
        used = True
        ch = st.get('channels')
        for x in names:
            if ch is None or 0 in ch:
                left.append(dict(parsed[x]))
            if ch is None or 1 in ch:
                right.append(dict(parsed[x]))
    if not used:
        left = [dict(parsed[n]) for n in order if n in parsed]
        right = [dict(f) for f in left]
    return _finish(left, right, None, warnings)


def format_filter(f):
    """One filter in Equalizer APO notation (used for display and export)."""
    t = f['type']
    name = {'LS1': 'LS 6dB', 'HS1': 'HS 6dB'}.get(t, t)
    s = f'{"ON" if f.get("on", True) else "OFF"} {name}'
    if f.get('slope') is not None:
        s += f' {f["slope"]:g} dB'
    s += f' Fc {f["fc"]:g} Hz'
    if 'gain' in f:
        s += f' Gain {f["gain"]:g} dB'
    if 'q' in f:
        s += f' Q {f["q"]:g}'
    return s


def export_text(left, right, preamp_db=None):
    """Equalizer APO text, the same format the import reads."""
    lines = []
    if preamp_db is not None:
        lines.append(f'Preamp: {preamp_db:g} dB')
    if left == right:
        lines += [f'Filter {i}: {format_filter(f)}' for i, f in enumerate(left, 1)]
    else:
        for name, lst in (('L', left), ('R', right)):
            lines.append(f'Channel: {name}')
            lines += [f'Filter {i}: {format_filter(f)}' for i, f in enumerate(lst, 1)]
    return '\n'.join(lines) + '\n'


# --- filter maths (RBJ Audio EQ Cookbook, the same formulas CamillaDSP uses) ---------

def _biquad(f, fs):
    """(b0, b1, b2, a0, a1, a2) for a second-order filter, or None for first-order types."""
    t = f['type']
    w0 = 2 * math.pi * f['fc'] / fs
    cw, sw = math.cos(w0), math.sin(w0)
    q = f.get('q') or DEFAULT_Q
    alpha = sw / (2 * q)
    if t == 'PK':
        a = 10 ** (f['gain'] / 40)
        return 1 + alpha * a, -2 * cw, 1 - alpha * a, 1 + alpha / a, -2 * cw, 1 - alpha / a
    if t in ('LS', 'HS'):
        a = 10 ** (f['gain'] / 40)
        if f.get('slope') is not None and f.get('q') is None:
            s = f['slope'] / 12.0
            alpha = sw / 2 * math.sqrt(max((a + 1 / a) * (1 / s - 1) + 2, 0.0))
        sa = 2 * math.sqrt(a) * alpha
        if t == 'LS':
            return (a * ((a + 1) - (a - 1) * cw + sa), 2 * a * ((a - 1) - (a + 1) * cw),
                    a * ((a + 1) - (a - 1) * cw - sa), (a + 1) + (a - 1) * cw + sa,
                    -2 * ((a - 1) + (a + 1) * cw), (a + 1) + (a - 1) * cw - sa)
        return (a * ((a + 1) + (a - 1) * cw + sa), -2 * a * ((a - 1) + (a + 1) * cw),
                a * ((a + 1) + (a - 1) * cw - sa), (a + 1) - (a - 1) * cw + sa,
                2 * ((a - 1) - (a + 1) * cw), (a + 1) - (a - 1) * cw - sa)
    if t == 'LP':
        return (1 - cw) / 2, 1 - cw, (1 - cw) / 2, 1 + alpha, -2 * cw, 1 - alpha
    if t == 'HP':
        return (1 + cw) / 2, -(1 + cw), (1 + cw) / 2, 1 + alpha, -2 * cw, 1 - alpha
    if t == 'NO':
        return 1, -2 * cw, 1, 1 + alpha, -2 * cw, 1 - alpha
    if t == 'BP':
        return alpha, 0, -alpha, 1 + alpha, -2 * cw, 1 - alpha
    if t == 'AP':
        return 1 - alpha, -2 * cw, 1 + alpha, 1 + alpha, -2 * cw, 1 - alpha
    return None


def filter_db(f, freq, fs):
    """Magnitude of one filter in dB at freq."""
    if not f.get('on', True):
        return 0.0
    t = f['type']
    if t in ('LP1', 'HP1', 'LS1', 'HS1'):
        k = math.tan(math.pi * f['fc'] / fs)
        z = cmath.exp(-1j * 2 * math.pi * freq / fs)       # z^-1
        if t == 'LP1':
            h = (k + k * z) / ((1 + k) + (k - 1) * z)
        elif t == 'HP1':
            h = (1 - z) / ((1 + k) + (k - 1) * z)
        else:
            # first-order shelf, centre at fc (geometric mean of pole and zero)
            a = 10 ** (f['gain'] / 40)
            s = 1j * math.tan(math.pi * freq / fs) / k     # bilinear-warped s / wc
            h = (s + a) / (s + 1 / a) if t == 'LS1' else a * (a * s + 1) / (s + a)
        return 20 * math.log10(max(abs(h), 1e-12))
    b0, b1, b2, a0, a1, a2 = _biquad(f, fs)
    z = cmath.exp(-1j * 2 * math.pi * freq / fs)
    h = (b0 + b1 * z + b2 * z * z) / (a0 + a1 * z + a2 * z * z)
    return 20 * math.log10(max(abs(h), 1e-12))


def freq_grid(fs, points=160, lo=10.0, hi=20000.0):
    hi = min(hi, fs * 0.49)
    return [lo * (hi / lo) ** (i / (points - 1)) for i in range(points)]


def response_db(filters, freqs, fs):
    return [sum(filter_db(f, x, fs) for f in filters) for x in freqs]


def max_boost_db(filters, fs):
    """Largest gain of the combined response (0 when the filters only cut)."""
    active = [f for f in filters if f.get('on', True)]
    if not active:
        return 0.0
    freqs = freq_grid(fs, 400) + [f['fc'] for f in active if f['fc'] < fs * 0.49]
    return max(0.0, max(response_db(active, freqs, fs)))


def auto_preamp_db(channel_sets, fs):
    """Negative gain that keeps the largest boost of any channel below 0 dBFS, rounded to 0.1 dB."""
    peak = max([max_boost_db(fl, fs) for fl in channel_sets] or [0.0])
    return -math.ceil(round(peak, 6) * 10) / 10 if peak > 0 else 0.0


def eq10_filters(bands):
    """User EQ (10 graphic bands in dB) as peaking filters."""
    out = []
    for fc, g in zip(EQ10_CENTRES, bands or []):
        try:
            g = float(g)
        except (TypeError, ValueError):
            continue
        if abs(g) >= 0.05:
            out.append({'type': 'PK', 'fc': float(fc), 'gain': round(g, 2), 'q': round(EQ10_Q, 4), 'on': True})
    return out


# --- CamillaDSP config ---------------------------------------------------------------

def chunksize_for(rate):
    return 1024 if rate <= 50000 else 2048 if rate <= 100000 else 4096


def _camilla_params(f, fs):
    t = f['type']
    fc = min(f['fc'], fs * 0.45)
    name = {'PK': 'Peaking', 'LS': 'Lowshelf', 'HS': 'Highshelf', 'LS1': 'LowshelfFO',
            'HS1': 'HighshelfFO', 'LP': 'Lowpass', 'HP': 'Highpass', 'LP1': 'LowpassFO',
            'HP1': 'HighpassFO', 'NO': 'Notch', 'BP': 'Bandpass', 'AP': 'Allpass'}[t]
    p = {'type': name, 'freq': round(fc, 2)}
    if t in GAIN_TYPES:
        p['gain'] = f['gain']
    if t in ('PK', 'NO', 'BP', 'AP', 'LP', 'HP'):
        p['q'] = f.get('q') or DEFAULT_Q
    elif t in ('LS', 'HS'):
        if f.get('q') is not None:
            p['q'] = f['q']
        elif f.get('slope') is not None:
            p['slope'] = f['slope']
        else:
            p['q'] = round(DEFAULT_Q, 4)
    return p


def camilla_config(rate, room=None, user=None, capture='hw:Loopback,1,0', playback='plug:dmixer',
                   fmt='S32_LE', title='streamer'):
    """Build the CamillaDSP config as a dict.

    room: {"enabled": bool, "left": [...], "right": [...]} (room correction, fixed per room)
    user: {"enabled": bool, "bands": [10 x dB]} (tone / graphic EQ from the web UI)
    The preamp is computed from both blocks together. Room filters count even while room EQ is
    off, so switching it for an A/B comparison does not change the level.
    """
    room = room or {}
    user = user or {}
    left = [f for f in room.get('left', []) if f.get('on', True)]
    right = [f for f in room.get('right', []) if f.get('on', True)]
    room_on = bool(room.get('enabled')) and bool(left or right)
    ufl = eq10_filters(user.get('bands')) if user.get('enabled', True) else []
    preamp = auto_preamp_db([left + ufl, right + ufl], rate)
    filters = {'preamp': {'type': 'Gain', 'parameters': {'gain': preamp, 'scale': 'dB'}}}
    pipeline = [{'type': 'Filter', 'description': 'headroom for the largest boost', 'names': ['preamp']}]
    if room_on:
        if left == right:
            names = []
            for i, f in enumerate(left, 1):
                filters[f'room_{i:02d}'] = {'type': 'Biquad', 'parameters': _camilla_params(f, rate)}
                names.append(f'room_{i:02d}')
            pipeline.append({'type': 'Filter', 'description': 'room EQ', 'channels': [0, 1], 'names': names})
        else:
            for ch, side, lst in ((0, 'l', left), (1, 'r', right)):
                names = []
                for i, f in enumerate(lst, 1):
                    filters[f'room_{side}_{i:02d}'] = {'type': 'Biquad', 'parameters': _camilla_params(f, rate)}
                    names.append(f'room_{side}_{i:02d}')
                if names:
                    pipeline.append({'type': 'Filter', 'description': f'room EQ {"left" if ch == 0 else "right"}',
                                     'channels': [ch], 'names': names})
    if ufl:
        names = []
        for i, f in enumerate(ufl, 1):
            filters[f'user_{i:02d}'] = {'type': 'Biquad', 'parameters': _camilla_params(f, rate)}
            names.append(f'user_{i:02d}')
        pipeline.append({'type': 'Filter', 'description': 'user EQ', 'channels': [0, 1], 'names': names})
    cs = chunksize_for(rate)
    return {
        'title': title,
        'description': 'Generated by streamer-config; edits are overwritten.',
        'devices': {
            'samplerate': int(rate), 'chunksize': cs, 'target_level': cs,
            'enable_rate_adjust': True, 'volume_ramp_time': 150.0,
            'capture': {'type': 'Alsa', 'channels': 2, 'device': capture, 'format': fmt},
            'playback': {'type': 'Alsa', 'channels': 2, 'device': playback, 'format': fmt},
        },
        'filters': filters,
        'pipeline': pipeline,
    }, preamp


def _yaml_scalar(v):
    if v is True:
        return 'true'
    if v is False:
        return 'false'
    if v is None:
        return 'null'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        r = repr(round(v, 6))
        return r if ('.' in r or 'e' in r) else r + '.0'
    v = str(v)
    if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', v) and v.lower() not in (
            'true', 'false', 'null', 'yes', 'no', 'on', 'off', 'y', 'n', '~'):
        return v                                     # plain scalar, as in the CamillaDSP examples
    return json.dumps(v)                             # JSON strings are valid YAML double-quoted strings


def to_yaml(obj, ind=0):
    """Minimal block-style YAML emitter for the config dicts above."""
    pad = ' ' * ind
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, dict) and v:
                out.append(f'{pad}{k}:')
                out.append(to_yaml(v, ind + 2))
            elif isinstance(v, list) and v and any(isinstance(x, (dict, list)) for x in v):
                out.append(f'{pad}{k}:')
                out.append(to_yaml(v, ind + 2))
            elif isinstance(v, list):
                out.append(f'{pad}{k}: [' + ', '.join(_yaml_scalar(x) for x in v) + ']')
            else:
                out.append(f'{pad}{k}: {_yaml_scalar(v)}')
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, dict):
                sub = to_yaml(v, ind + 2).split('\n')
                out.append(f'{pad}- ' + sub[0].lstrip())
                out += sub[1:]
            else:
                out.append(f'{pad}- {_yaml_scalar(v)}')
    return '\n'.join(x for x in out if x != '')


# --- CamillaDSP websocket (minimal RFC 6455 client, text frames only) -------------------

def ws_command(cmd, host='127.0.0.1', port=1234, timeout=3.0):
    """Send one command ("Reload", or {"SetConfigFilePath": "..."}) and return the decoded reply."""
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f'GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n'
                      f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                      'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        buf = b''
        while b'\r\n\r\n' not in buf:
            chunk = sock.recv(1024)
            if not chunk:
                raise OSError('websocket handshake: connection closed')
            buf += chunk
        head, _, rest = buf.partition(b'\r\n\r\n')
        if b' 101 ' not in head.split(b'\r\n', 1)[0]:
            raise OSError('websocket handshake refused')
        payload = json.dumps(cmd).encode()
        mask = os.urandom(4)
        n = len(payload)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                               bytes([0x80 | 126]) + struct.pack('>H', n) if n < 65536 else
                               bytes([0x80 | 127]) + struct.pack('>Q', n))
        sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        buf = rest

        def need(k):
            nonlocal buf
            while len(buf) < k:
                chunk = sock.recv(4096)
                if not chunk:
                    raise OSError('websocket: connection closed')
                buf += chunk
            out, buf = buf[:k], buf[k:]
            return out

        while True:
            b1, b2 = need(2)
            op, ln = b1 & 0x0f, b2 & 0x7f
            if ln == 126:
                ln = struct.unpack('>H', need(2))[0]
            elif ln == 127:
                ln = struct.unpack('>Q', need(8))[0]
            if b2 & 0x80:
                need(4)                              # servers do not mask, but be lenient
            data = need(ln)
            if op == 1:
                return json.loads(data.decode())
            if op == 8:
                raise OSError('websocket closed by camilladsp')
    finally:
        try:
            # A masked close frame (code 1000), so CamillaDSP does not log
            # "Lost connection: WebSocket protocol error" for every command.
            close_mask = os.urandom(4)
            sock.sendall(bytes([0x88, 0x82]) + close_mask + bytes(b ^ close_mask[i % 4] for i, b in enumerate(b'\x03\xe8')))
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


def ws_ok(reply, cmd_name):
    r = (reply or {}).get(cmd_name) or {}
    return r.get('result') == 'Ok'


# --- test signals for room measurement --------------------------------------------------

def _write_wav(path, rate, left, right):
    """left/right: lists of floats -1..1 (or None for silence). 16-bit stereo."""
    n = len(left if left is not None else right)
    frames = bytearray(4 * n)
    lv = left or [0.0] * n
    rv = right or [0.0] * n
    for i in range(n):
        struct.pack_into('<hh', frames, 4 * i,
                         int(max(-1.0, min(1.0, lv[i])) * 32767), int(max(-1.0, min(1.0, rv[i])) * 32767))
    tmp = path + '.tmp'
    with wave.open(tmp, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(bytes(frames))
    os.replace(tmp, path)


def log_sweep(rate, seconds=10.0, f1=20.0, f2=20000.0, level_db=-12.0, fade=0.05):
    """Exponential (Farina) sweep, peak at level_db dBFS, short fades at both ends."""
    f2 = min(f2, rate * 0.45)
    n = int(rate * seconds)
    k = math.log(f2 / f1)
    amp = 10 ** (level_db / 20)
    c = 2 * math.pi * f1 * seconds / k
    nf = max(1, int(rate * fade))
    out = [0.0] * n
    sin, exp = math.sin, math.exp
    for i in range(n):
        t = i / rate
        g = amp
        if i < nf:
            g *= i / nf
        elif i > n - nf:
            g *= (n - i) / nf
        out[i] = g * sin(c * (exp(t * k / seconds) - 1))
    return out


def pink_noise(rate, seconds=10.0, level_db=-18.0, seed=1):
    """Pink noise (Paul Kellet's filter) scaled to level_db dBFS RMS."""
    rnd = random.Random(seed)
    n = int(rate * seconds)
    b0 = b1 = b2 = b3 = b4 = b5 = b6 = 0.0
    out = [0.0] * n
    g = rnd.gauss
    for i in range(n):
        w = g(0, 1)
        b0 = 0.99886 * b0 + w * 0.0555179
        b1 = 0.99332 * b1 + w * 0.0750759
        b2 = 0.96900 * b2 + w * 0.1538520
        b3 = 0.86650 * b3 + w * 0.3104856
        b4 = 0.55000 * b4 + w * 0.5329522
        b5 = -0.7616 * b5 - w * 0.0168980
        out[i] = b0 + b1 + b2 + b3 + b4 + b5 + b6 + w * 0.5362
        b6 = w * 0.115926
    rms = math.sqrt(sum(x * x for x in out) / n) or 1.0
    s = 10 ** (level_db / 20) / rms
    return [x * s for x in out]


def write_signal(path, kind, side, rate, seconds, level_db):
    """kind 'sweep' or 'pink'; side 'left', 'right' or 'both'."""
    if kind == 'sweep':
        sig = log_sweep(rate, seconds, level_db=level_db)
    elif kind == 'pink':
        sig = pink_noise(rate, seconds, level_db=level_db)
    else:
        raise ValueError(kind)
    _write_wav(path, rate, sig if side in ('left', 'both') else None,
               sig if side in ('right', 'both') else None)


def wav_info(path):
    with wave.open(path, 'rb') as w:
        return {'channels': w.getnchannels(), 'rate': w.getframerate(), 'width': w.getsampwidth(),
                'seconds': round(w.getnframes() / float(w.getframerate()), 2)}


def route_wav(src, dst, side):
    """Copy an uploaded WAV so it plays on one side only (mono files: on the chosen side(s);
    stereo files: the other channel is silenced unless side is 'both')."""
    with wave.open(src, 'rb') as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        data = w.readframes(n)
    if ch not in (1, 2):
        raise ValueError('only mono or stereo WAV files')
    fw = 2 * width
    out = bytearray(n * fw)
    for k in range(width):
        lsrc = data[k::ch * width]
        rsrc = data[(width if ch == 2 else 0) + k::ch * width]
        if side in ('left', 'both'):
            out[k::fw] = lsrc
        if side in ('right', 'both'):
            out[width + k::fw] = rsrc
    tmp = dst + '.tmp'
    with wave.open(tmp, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(bytes(out))
    os.replace(tmp, dst)
