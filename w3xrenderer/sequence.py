from __future__ import annotations

# Canonical order for the generated frame layout.  The infantry rows follow
# RA2Scripts' 步兵序列.xls output order and the direction semantics documented
# by INI Weaver's seqacts.js: 8-facing rows use third=frame count, single rows
# use third=0, and single-direction rows may carry a final facing letter.
#
# A row value is (label, action types, canonical kind, default facing).  The
# first enabled clip for a row supplies its start/frames values; any other
# enabled clip mapped to the same row still occupies frames in the exported
# sequence (kept in the cursor so later rows retain their real binary offsets).
INFANTRY_ROWS = (
    ("Ready", ("Stand",), "multi", None),
    ("Guard", (), "multi", None),
    ("Walk", ("Walk",), "multi", None),
    ("FireUp", ("FireUp", "Fire"), "multi", None),
    ("Idle1", ("Idle1",), "single_dir", "S"),
    ("Idle2", ("Idle2",), "single_dir", "E"),
    ("Crawl", ("Crawl",), "multi", None),
    ("Die1", ("Die1", "Die"), "single", "S"),
    ("Die2", ("Die2",), "single", "E"),
    ("Cheer", ("Cheer",), "single_dir", "E"),
    ("FireProne", ("FireProne",), "multi", None),
    ("Tread", ("Tread",), "multi", None),
    ("Swim", ("Swim",), "multi", None),
    ("WetAttack", ("WetAttack",), "multi", None),
    ("WetIdle1", ("WetIdle1",), "single_dir", "S"),
    ("WetIdle2", ("WetIdle2",), "single_dir", "E"),
    ("WetDie1", ("WetDie1",), "single", "S"),
    ("WetDie2", ("WetDie2",), "single", "E"),
    ("Deploy", ("Deploy",), "dynamic", None),
    ("Deployed", ("Deployed",), "dynamic", None),
    ("DeployedFire", ("DeployedFire",), "dynamic", None),
    ("Undeploy", ("Undeploy",), "dynamic", None),
)

# Direction blocks are rendered from the up-facing view:
#   infantry: -45 per direction -> up, up-left, left, down-left, ...
#   vehicles: +45 per direction -> up, up-right, right, down-right, ...
# The engine's direction letters are mapped by the arrows in seqacts.js:
#   N=↗ NE=→ E=↘ SE=↓ S=↙ SW=← W=↖ NW=↑.
INFANTRY_SEQ_DIR_RENDER_ORDER = ("NW", "W", "SW", "S", "SE", "E", "NE", "N")

INFANTRY_ACTION_ROW = {
    action: index
    for index, (_, actions, _, _) in enumerate(INFANTRY_ROWS)
    for action in actions
}

# Order of the exported frame stream.  This is also the order in which the
# sequence rows above are laid out, so a row's start frame is a direct offset
# into the exported body frames.
ACTION_ORDER = {
    "vehicle": [
        "Stand", "Walk", "Fire", "FireUp", "Deploy", "Undeploy",
        "Deployed", "DeployedFire", "Die", "Die1", "Die2",
    ],
    "infantry": [
        action
        for (_, actions, _, _) in INFANTRY_ROWS
        for action in actions
    ],
}


def order_clips(clips: list[dict], asset_type: str) -> list[dict]:
    order = ACTION_ORDER.get("vehicle" if asset_type == "air" else asset_type, [])
    pos = {action: index for index, action in enumerate(order)}
    indexed = list(enumerate(clips))
    indexed.sort(key=lambda item: (pos.get(item[1].get("actionType", ""), 999 + item[0]), item[0]))
    return [clip for _, clip in indexed]


def _clip_directions(project: dict, clip: dict) -> int:
    count = clip.get("directionCount")
    if count:
        return max(1, int(count))
    if project.get("assetType") in ("vehicle", "air"):
        return int(project.get("directions", 32))
    if project.get("assetType") == "infantry":
        return 8
    return 4


def _clip_frames(clip: dict) -> int:
    return max(1, int(clip.get("outputFrames", 1)))


def _group_span(project: dict, clips: list[dict]) -> int:
    return sum(_clip_frames(clip) * _clip_directions(project, clip) for clip in clips)


def _sequence_direction(clip: dict, default: str | None) -> str | None:
    value = str(clip.get("sequenceDir") or "").upper()
    return value if value in INFANTRY_SEQ_DIR_RENDER_ORDER else default


def _direction_block_index(project: dict, clip: dict, direction: str | None, direction_count: int) -> int:
    if direction_count <= 1:
        return 0
    try:
        target_angle = INFANTRY_SEQ_DIR_RENDER_ORDER.index(direction or "NW") * 45.0
    except ValueError:
        target_angle = 0.0
    rotation = (float(project.get("sceneRotation", 0.0) or 0.0)
                + float(clip.get("rotation", 0.0) or 0.0))
    clockwise = str(project.get("assetType") or "").lower() in ("vehicle", "building", "air")
    delta = ((rotation - target_angle) if clockwise else (target_angle - rotation)) % 360.0
    return int(round(delta / (360.0 / direction_count))) % direction_count


def _sequence_line(label: str, start: int, turn: int, slot: int, facing: str | None) -> str:
    values = [str(start), str(turn), str(slot)]
    if facing:
        values.append(facing)
    return "%s=%s" % (label, ",".join(values))


def _generate_infantry(project: dict, clips: list[dict]) -> str:
    base = project.get("output", {}).get("baseName") or project.get("name") or "UNIT"
    groups: dict[int, list[dict]] = {}
    for clip in clips:
        index = INFANTRY_ACTION_ROW.get(clip.get("actionType") or "")
        if index is not None:
            groups.setdefault(index, []).append(clip)

    lines = ["[%sSequence]" % base]
    cursor = 0
    row_values: dict[str, tuple[int, int, int, str | None]] = {}
    for index, (label, _actions, kind, default_facing) in enumerate(INFANTRY_ROWS):
        if label == "Guard":
            start, turn, slot, facing = row_values.get("Ready", (0, 0, 0, None))
            lines.append(_sequence_line(label, start, turn, slot, facing))
            row_values[label] = (start, turn, slot, facing)
            continue
        group = groups.get(index, [])
        if group:
            first = group[0]
            directions = _clip_directions(project, first)
            frames = _clip_frames(first)
            if kind in ("single", "single_dir"):
                direction = _sequence_direction(first, default_facing)
                block = _direction_block_index(project, first, direction, directions)
                start = cursor + block * frames
                turn = frames
                slot = 0
                facing = direction if kind == "single_dir" else None
            else:
                start = cursor
                turn = frames
                slot = frames if directions > 1 else 0
                facing = None
        else:
            start = cursor
            turn = 0
            slot = 0
            facing = default_facing if kind == "single_dir" else None
        lines.append(_sequence_line(label, start, turn, slot, facing))
        row_values[label] = (start, turn, slot, facing)
        cursor += _group_span(project, group)
    return "\n".join(lines) + "\n"


def _generate_vehicle(project: dict, clips: list[dict]) -> str:
    base = project.get("output", {}).get("baseName") or project.get("name") or "UNIT"
    facings = int(project.get("directions", 32) or 32)
    by_action: dict[str, list[dict]] = {}
    for clip in clips:
        by_action.setdefault(clip.get("actionType") or "", []).append(clip)

    stand = by_action.get("Stand", [])
    walk = by_action.get("Walk", [])
    fire = [clip for clip in clips if (clip.get("actionType") or "") in ("Fire", "FireUp")]
    stand_frames = _clip_frames(stand[0]) if stand else 0
    walk_frames = _clip_frames(walk[0]) if walk else 0
    firing_frames = _clip_frames(fire[0]) if fire else 0
    start_walk = _group_span(project, stand)
    start_firing = start_walk + _group_span(project, walk)

    lines = [
        "[%s]" % base,
        "Voxel=no",
        "Cameo=DRONICON",
        "AltCameo=DRONICON",
        "PrimaryFireFLH=0,0,0",
        "Remapable=yes",
        "Facings=%d" % facings,
        "WalkFrames=%d" % walk_frames,
        "StartWalkFrame=%d" % start_walk,
        "StandingFrames=%d" % stand_frames,
        "StartStandFrame=0",
        "StartFiringFrame=%d" % start_firing,
        "FiringFrames=%d" % firing_frames,
        "FireUp=%d" % firing_frames,
        "Rotates=yes",
        "Shadow=yes",
        "UseTurretShadow=yes",
    ]
    return "\n".join(lines) + "\n"


def generate_sequence_ini(project: dict) -> str:
    """Generate RA2Scripts/INI-Weaver compatible sequence text.

    Infantry gets an ``Art_InfantrySequence`` section whose rows use
    start,turn,slot[,facing].  Vehicles get an art section (Voxel/Cameo/
    WalkFrames/...).  Buildings intentionally return an empty string in M1.
    """
    asset_type = project.get("assetType")
    if asset_type not in ("vehicle", "infantry", "air"):
        return ""
    clips = order_clips(
        [clip for clip in project.get("clips", []) if clip.get("enabled")],
        asset_type,
    )
    if asset_type == "infantry":
        return _generate_infantry(project, clips)
    return _generate_vehicle(project, clips)
