"""Read runtime parameter-index/channel-map v1 files without embedding detector wiring."""
import hashlib
from ipaddress import IPv4Address
from pathlib import Path
import shlex


def number(text, maximum=999999):
    if not text.isascii() or not text.isdecimal() or str(int(text)) != text or int(text) > maximum:
        raise ValueError('invalid unsigned decimal: ' + text)
    return int(text)


def read_file(path, kind):
    directives, rows = {}, []
    for line in Path(path).read_text().splitlines():
        if line.startswith('#!'):
            fields = [field for field in shlex.split(line[2:], comments=True) if field]
            if not fields or fields[0] in directives:
                raise ValueError(f'{path}: empty or repeated directive')
            directives[fields[0]] = fields[1:]
        else:
            fields = [field for field in shlex.split(line, comments=True) if field]
            if fields:
                rows.append(fields)
    if directives.get('format') != [kind, 'v1']:
        raise ValueError(f'{path}: expected {kind} v1')
    return directives, rows


class ParameterMap:
    def __init__(self, index, run, allow_unassigned=False):
        index = Path(index).resolve()
        if type(run) is not int or not 0 <= run <= 999999:
            raise ValueError('param_run must be an integer in 0..999999')
        directives, rows = read_file(index, 'param_index')
        if len(directives.get('run_series', [])) != 1:
            raise ValueError('index must name one run series')
        chosen, ranges = {}, {}
        for row in rows:
            if len(row) != 5 or row[3] not in ('yes', 'no'):
                raise ValueError('invalid parameter index row')
            kind, first, last, required, filename = row
            first, last = number(first), number(last)
            if first > last:
                raise ValueError('reversed run range')
            if kind not in ('detector_def', 'channel_map'):
                continue
            if required != 'yes' or Path(filename).is_absolute():
                raise ValueError('detector/map rows must be required and relative')
            if any(first <= b and a <= last for a, b in ranges.setdefault(kind, [])):
                raise ValueError('overlapping run ranges for ' + kind)
            ranges[kind].append((first, last))
            if first <= run <= last:
                chosen[kind] = (index.parent / filename, first, last)
        if set(chosen) != {'detector_def', 'channel_map'}:
            raise ValueError('run not covered by detector definition and channel map')
        defs = {}
        dd, rows = read_file(chosen['detector_def'][0], 'detector_def')
        for row in rows:
            if len(row) < 6:
                raise ValueError('invalid detector definition row')
            detector = row[0]
            if detector not in ('SC', 'MRPC', 'AC', 'TRIG', 'REFC'):
                raise ValueError('unknown detector: ' + detector)
            module, layer, segments, sides = [number(x, 255 if i < 2 else 999999) for i, x in enumerate(row[1:5])]
            key = (detector, module, layer)
            if key in defs or segments < 1 or sides not in (1, 2) or row[5] not in ('L', 'LT'):
                raise ValueError('invalid/duplicate detector definition')
            defs[key] = (segments, sides)
        if not defs:
            raise ValueError('empty detector definition')
        md, rows = read_file(chosen['channel_map'][0], 'channel_map')
        valid = md.get('valid_runs', [])
        if len(valid) != 2:
            raise ValueError('channel map needs valid_runs')
        first, last = map(number, valid)
        if first > chosen['channel_map'][1] or last < chosen['channel_map'][2]:
            raise ValueError('map valid_runs does not cover its index range')
        self.labels, logical, names = {}, set(), set()
        self.unassigned = 0
        for row in rows:
            if len(row) != 8:
                raise ValueError('channel map row must have eight columns')
            ip, ch, detector, module, layer, segment, side, name = row
            module, layer = number(module, 255), number(layer, 255)
            segment, side = number(segment), number(side, 1)
            key = (detector, module, layer, segment, side)
            limits = defs.get(key[:3])
            if limits is None or segment >= limits[0] or side >= limits[1] or key in logical or name in names:
                raise ValueError('invalid or duplicate detector channel/name')
            logical.add(key)
            names.add(name)
            if ip == '-' or ch == '-':
                if (ip, ch) != ('-', '-') or not allow_unassigned:
                    raise ValueError('unassigned channel is not permitted')
                self.unassigned += 1
                continue
            address = str(IPv4Address(ip))
            channel = number(ch, 63)
            if (address, channel) in self.labels:
                raise ValueError('duplicate physical channel')
            self.labels[(address, channel)] = dict(detector=detector, module=str(module), layer=str(layer),
                                                  segment=str(segment), side=str(side), name=name,
                                                  plane=f'{detector}/M{module}/L{layer}')
        self.info = {'run_series': directives['run_series'][0], 'param_run': run,
                     'index': str(index), 'unassigned': self.unassigned,
                     'sha256': {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in [index, chosen['detector_def'][0], chosen['channel_map'][0]]}}

    def bind(self, boards, offsets):
        if set(offsets) != {'up', 'low'} or set(offsets.values()) != {0, 32} or any(type(x) is not int for x in offsets.values()):
            raise ValueError('slot_channel_offsets must explicitly assign 0 and 32 to up/low')
        result = {}
        for board, (ip, slots) in boards.items():
            for slot in slots:
                for ch in range(32):
                    result[(board, slot, ch)] = self.labels.get((str(IPv4Address(ip)), offsets[slot] + ch))
        self.info['slot_channel_offsets'] = dict(offsets)
        return result
