#!/usr/bin/env python3
"""Read FileSink TF/STF headers and count coverage, including per-FEM coverage and HR-TDC heartbeat delimiter counters."""
import argparse
from collections import Counter, defaultdict
import json
import mmap
from pathlib import Path
import struct
import sys

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--format-dir", default=str(Path(__file__).resolve().parents[1] / "nestdaq/lib"))
parser.add_argument("--b2tt", action="store_true", help="count Receiver B2TT records by STF creation second")
parser.add_argument("--allow-header-only-tail", action="store_true",
                    help="record a final TF header followed immediately by the FileSink trailer")
parser.add_argument("paths", nargs="+", type=Path)
args = parser.parse_args()
sys.path.insert(0, args.format_dir)
from timeframe import FS_HEAD, FS_TAIL, HBF_MAGIC, STF, STF_MAGIC, TF, TF_MAGIC

PREFIX = struct.Struct("<QIHH")
DELIMITERS = struct.Struct("<QQ")
WORD = struct.Struct("<Q")
FILE_META = struct.Struct("<QQQqq")

def count_b2tt(raw, cursor, end, counts):
    # Stream record header and v2 trigger bits from highp-analyzer B2ttRecord.hh.
    while cursor + PREFIX.size <= end:
        magic, length, hsize, _ = PREFIX.unpack_from(raw, cursor)
        hbf_end = cursor + length
        if magic != HBF_MAGIC or hsize != PREFIX.size or length < hsize or hbf_end > end:
            counts["bad_hbf_headers"] += 1
            return
        word_offset = cursor + hsize
        while word_offset + WORD.size <= hbf_end:
            word = WORD.unpack_from(raw, word_offset)[0]
            if word >> 58 != 0x2b:
                word_offset += WORD.size
                continue
            version = word >> 54 & 15
            record_type = word >> 50 & 15
            word_count = word >> 44 & 63
            next_offset = word_offset + word_count * WORD.size
            if not word_count or next_offset > hbf_end:
                counts["bad_b2tt_lengths"] += 1
                break
            counts[f"record_{version}_{record_type}"] += 1
            if record_type == 1 and word_count == 5:
                fields = WORD.unpack_from(raw, word_offset + WORD.size)[0]
                trigger_type = fields >> 28 & 15
                counts[f"trigger_type_{trigger_type}"] += 1
                if version == 2:
                    flags = fields >> 17 & 7  # time valid, HBU synced, standalone
                    counts[f"trigger_v2_flags_{flags:03b}"] += 1
            word_offset = next_offset
        cursor = hbf_end

def scan(path):
    ids = Counter()
    shapes = Counter()
    board_mask_by_id = defaultdict(int)
    radmon_second_by_id = {}
    receiver_records_by_second = defaultdict(Counter)
    b2tt_by_second = defaultdict(Counter)
    declared_count_mismatches = Counter()
    heartbeat = defaultdict(Counter)
    heartbeat_flags = defaultdict(Counter)
    ids_with_all_fems_in_one_record = set()
    full_ids = set()
    board_ids = (17, 18, 30, 31, 32, 33, 34, 35, 36)
    expected_fems = {0xc0a80a00 | board for board in board_ids}
    bytes_by_source = Counter()
    counts_by_source = Counter()
    flags_by_source = defaultdict(Counter)
    frames_by_second = Counter()
    ids_by_shapes = defaultdict(set)
    backwards = duplicate_sources = mismatched_ids = 0
    previous = None
    tf_bytes = 0
    header_only_tail = None

    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        if hasattr(raw, "madvise"):
            raw.madvise(mmap.MADV_SEQUENTIAL)
        magic, header_size, _, _ = PREFIX.unpack_from(raw)
        if magic != FS_HEAD or header_size != 304:
            raise ValueError("invalid FileSink header")
        _, _, run, start, _ = FILE_META.unpack_from(raw, 8)
        offset = header_size
        stop = None
        while offset < len(raw):
            magic, size, hsize, _ = PREFIX.unpack_from(raw, offset)
            end = offset + size
            if magic == FS_TAIL:
                if end != len(raw) or size != 304:
                    raise ValueError(f"invalid trailer at {offset}")
                _, _, tail_run, _, stop = FILE_META.unpack_from(raw, offset + 8)
                if run != tail_run:
                    raise ValueError("trailer run number mismatch")
                break
            if magic != TF_MAGIC or hsize != TF.size or size < hsize or offset + hsize > len(raw):
                raise ValueError(f"invalid TF at {offset}")
            _, _, _, kind, frame, nsrc = TF.unpack_from(raw, offset)
            if end > len(raw):
                receiver_tail_offset = offset + hsize
                if (not args.allow_header_only_tail or receiver_tail_offset + 304 != len(raw)
                        or PREFIX.unpack_from(raw, receiver_tail_offset)[0] != FS_TAIL):
                    raise ValueError(f"incomplete TF at {offset}")
                header_only_tail = dict(offset=offset, frame_id=frame, declared_bytes=size,
                                        missing_bytes=size - hsize, was_already_seen=frame in ids)
                offset = receiver_tail_offset
                continue
            ids[frame] += 1
            backwards += previous is not None and frame < previous
            previous = frame
            tf_bytes += size
            cursor = offset + hsize
            sources = set()
            matching_sources = set()
            timestamp = None
            count = 0
            while cursor < end:
                if cursor + STF.size > end:
                    raise ValueError(f"STF header crosses TF boundary at {cursor}")
                smagic, ssize, shsize, stype, sframe, ftype, fem, _, sec, _ = STF.unpack_from(raw, cursor)
                if smagic != STF_MAGIC or shsize != STF.size or ssize < shsize or cursor + ssize > end:
                    raise ValueError(f"invalid STF at {cursor}")
                count += 1
                duplicate_sources += fem in sources
                mismatched_ids += frame != sframe
                sources.add(fem)
                if fem in expected_fems and frame == sframe:
                    matching_sources.add(fem)
                    board_mask_by_id[frame] |= 1 << (fem & 255)
                    if fem & 255 == 17:
                        radmon_second_by_id.setdefault(frame, sec)
                    elif fem & 255 == 18:
                        records = receiver_records_by_second[sec]
                        records["stfs"] += 1
                        records["bytes"] += ssize
                        records["min_id"] = min(records.get("min_id", frame), frame)
                        records["max_id"] = max(records.get("max_id", frame), frame)
                        if ssize == shsize + PREFIX.size + DELIMITERS.size:
                            hm, hl, hh, _ = PREFIX.unpack_from(raw, cursor + shsize)
                            first, second = DELIMITERS.unpack_from(raw, cursor + ssize - 16)
                            if (hm, hl, hh) == (HBF_MAGIC, 32, 16) and first >> 58 == 0x1c and second >> 58 == 0x1e:
                                records["delimiter_only"] += 1
                                records["delimiter_id_matches_stf"] += (first & 0xffffff) == frame
                        if args.b2tt and ssize > shsize + PREFIX.size + DELIMITERS.size:
                            count_b2tt(raw, cursor + shsize, cursor + ssize, b2tt_by_second[sec])
                name = str(fem & 255)
                bytes_by_source[name] += ssize
                counts_by_source[name] += 1
                flags_by_source[name][stype] += 1
                if ftype == 2 and ssize >= shsize + 32:
                    first, second = DELIMITERS.unpack_from(raw, cursor + ssize - 16)
                    stats = heartbeat[name]
                    if first >> 58 == 0x1c and second >> 58 == 0x1e:
                        generated = (second >> 20) & 0xfffff
                        transferred = second & 0xfffff
                        stats["pairs"] += 1
                        stats["generated_sum"] += generated
                        stats["transferred_sum"] += transferred
                        stats["generated_gt_transferred"] += generated > transferred
                        stats["transferred_gt_generated"] += transferred > generated
                        heartbeat_flags[name][(first >> 40) & 0xffff] += 1
                    else:
                        stats["other_tail"] += 1
                timestamp = sec if timestamp is None else min(sec, timestamp)
                cursor += ssize
            if count != nsrc:
                declared_count_mismatches[f"{kind:#06x}:{nsrc}/{count}"] += 1
            if matching_sources == expected_fems:
                ids_with_all_fems_in_one_record.add(frame)
                if kind == 0 and count == nsrc == len(expected_fems):
                    full_ids.add(frame)
            shape = f"{kind:#06x}:" + ",".join(str(f & 255) for f in sorted(sources))
            shapes[shape] += 1
            ids_by_shapes[shape].add(frame)
            if timestamp is not None:
                frames_by_second[timestamp] += 1
            offset = end
        if stop is None:
            raise ValueError("missing FileSink trailer")
    ordered = sorted(ids)
    largest_gap = max((b - a - 1 for a, b in zip(ordered, ordered[1:])), default=0)
    unique_stf = Counter()
    complete_mask = sum(1 << board for board in board_ids)
    ids_with_all_fems = 0
    for mask in board_mask_by_id.values():
        ids_with_all_fems += mask == complete_mask
        for board in board_ids:
            unique_stf[board] += bool(mask & (1 << board))
    receiver_mask = 1 << 18
    radmon_receiver_by_second = defaultdict(Counter)
    longest_receiver_gap = current_gap = 0
    previous_reference = None
    for frame in sorted(radmon_second_by_id):
        observed = bool(board_mask_by_id[frame] & receiver_mask)
        sec = radmon_second_by_id[frame]
        counts = radmon_receiver_by_second[sec]
        counts["radmon_ids"] += 1
        counts["receiver_ids"] += observed
        if observed:
            current_gap = 0
        elif previous_reference is not None and frame == previous_reference + 1:
            current_gap += 1
        else:
            current_gap = 1
        longest_receiver_gap = max(longest_receiver_gap, current_gap)
        previous_reference = frame
    return dict(run=run, file_start=start, file_stop=stop, tf_count=sum(ids.values()),
                min_id=ordered[0], max_id=ordered[-1], unique_ids=len(ids),
                ids_absent_in_span=ordered[-1] - ordered[0] + 1 - len(ids),
                largest_gap=largest_gap, duplicate_id_entries=sum(ids.values())-len(ids),
                backward_steps=backwards, duplicate_sources=duplicate_sources,
                mismatched_stf_ids=mismatched_ids, tf_bytes=tf_bytes,
                header_only_tail=header_only_tail, shapes=shapes,
                unique_ids_by_shape={key: len(value) for key, value in ids_by_shapes.items()},
                stf_counts=counts_by_source, unique_stf_ids=unique_stf,
                full_ids=len(full_ids), ids_with_all_fems=ids_with_all_fems,
                ids_with_all_fems_in_one_record=len(ids_with_all_fems_in_one_record),
                all_fems_only_across_records=ids_with_all_fems - len(ids_with_all_fems_in_one_record),
                radmon_receiver_by_second=radmon_receiver_by_second,
                receiver_records_by_second=receiver_records_by_second,
                b2tt_by_second=b2tt_by_second,
                longest_receiver_gap_with_radmon=longest_receiver_gap,
                declared_count_mismatches=declared_count_mismatches,
                heartbeat=heartbeat, heartbeat_flags=heartbeat_flags, stf_bytes=bytes_by_source, stf_types=flags_by_source,
                stf_timestamp_min=min(frames_by_second), stf_timestamp_max=max(frames_by_second))

for path in args.paths:
    print(json.dumps(scan(path), sort_keys=True), flush=True)
