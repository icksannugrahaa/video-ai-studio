"""Storyboard planning and prompt-based editing with the user's chat model.

The LLM returns JSON ``{"title", "bible", "scenes": [{"visual_prompt",
"continues", "narration", "duration"}]}``. The bible (character, world,
style) is stored once and prepended verbatim to every clip prompt by
:func:`clip_prompt`, so separately generated clips share one character and
one place; scene prompts only describe the shot. Visual prompts are English
(video models follow English best); narration is in the project language.
"""

from __future__ import annotations

import json
import re

from app.pipeline import genres

WORDS_PER_SECOND = 2.4  # comfortable narration pace (id/en)
MIN_CLIP_SECONDS = 4

_SYSTEM = """You are a short-form video director. Plan a video as a sequence of scenes.
Each scene becomes ONE separately generated AI video clip. Clips are generated independently, so consistency
comes only from a fixed "bible" that the app prepends, word for word, to every clip prompt.

The idea may be one short, plain sentence: treat it as a client brief and direct it like a professional production.
Keep everything the user asked for exactly (characters, topic, place, style, language); decide everything they left
open: audience, tone, the hook of the first seconds, how the video builds, and how it ends. The result must feel
filmed and edited by a professional crew, with every shot having a reason to exist.

{genre}
{series}

First turn the idea — however short or vague — into a concrete "concept" (English) and build every scene on it:
- "promise": the one thing the viewer must get from this video, as the title would promise it (e.g. "counting
  from 1 to 5 with fruit", "a contract wife slowly melts a cold CEO", "a cat's funny morning routine").
- "beats": the ordered story beats that deliver the promise, following the genre structure above, each beat one
  or more scenes, with no filler. A story never jumps straight to its main event: it earns it.
{teaching}
The narration says exactly what is shown at that moment.
One clear main action per scene (4-5 seconds is too short for more), described with concrete body movement.
{craft}
"bible" (English):
- "character": the main character, 40-80 words — or, when the idea asks for several characters, a cast of 2-4
  (prefer 1 teacher/lead + 2-3 clearly distinct students rather than 5+ people: more than 4 people in one frame causes
  AI video models to clone or merge faces), each written as "Name: traits" with 30-50 words of clearly different traits
  (25-35 words each for a cast of 4; refer to them by name in the scenes, and name everyone who is in view) — written
  once and never varied. Concrete, unambiguous traits that lock ONE unmistakable face and silhouette across every clip
  and camera angle: species/type; exact visual style proportions (e.g. "stylized 3D CGI cartoon proportions, oversized
  round head, large glossy dark-brown animated eyes, smooth matte clay-like skin" for 3D kids animation); ethnicity and
  skin tone; exact age, relative height and posture (who stands tall vs who sits); face shape, eyebrows, eyes, nose and
  lips; exact hair colour, parting, bangs, braids/bun; 1-2 unmistakable signature accessories (e.g. "small white oval hair
  clip on screen-left", "small white pearl stud earrings"); exact solid outfit colours with collar/button details; and
  fixed screen-left-to-screen-right position. Make it ORIGINAL and clearly different from copyrighted characters.
  If the story has no single main character, describe the recurring subject instead.
- "world": what every place of the story shares, 30-60 words: city/region and country, era, architecture, building
  materials, colour palette, vehicles, vegetation, climate. No readable signs, labels or lettering anywhere:
  generated text comes out garbled. If the story is in Jakarta, every street, shop, train and skyline must look like
  Jakarta, Indonesia — never like another country. Do NOT describe a single room here and do NOT list story props
  (it is pasted into every shot, so a sink named here would appear in every room).
- "locations": every place the scenes use, each written ONCE and pasted word for word into every scene set there,
  so a room looks the same every time it appears: [{{"name": "<short unique name, e.g. Arga's office>", "look":
  "<40-70 words: the fixed layout seen from the main camera side (what is on the screen-left, screen-right and back wall,
  where the windows and the door are), the fixed furniture with colours and materials, fixed seating/standing order from
  screen-left to screen-right (never swap which side of the table people sit on between angles), the floor and walls, and its
  light for each time of day it appears in (e.g. day: soft daylight from the tall windows on the left; night: warm
  desk lamp on the right, city lights outside)>"}}]. Movable story props belong in the scenes, not here.
- "style": one line that fixes the look of the whole video: the medium the user asked for (if they named none, use
  the genre's look), the lens look, lighting approach, colour palette and grade, and surface texture. Never name
  studios, artists or franchises. No empty hype words ("masterpiece", "8K", "ultra realistic").

"scenes": each scene has
- "location": the exact "name" of one of the bible locations.
- "visual_prompt": English, 60-100 words, ONLY what is specific to this shot, in exactly this form, because each clip
  is generated without seeing the others and must be told everything it needs:
  "<exact spot inside the location; shot size and lens feel; one camera behaviour with its speed (locked-off, slow
  dolly, gentle handheld); the light, copied from the location's light for this time of day>. START: <the first
  frame: where each person is, what their hands hold, and every story object with its exact count and position>.
  ACTION: <one physical action told from its first moment to its last (how the body moves and how much, e.g. "leans
  forward, lifts the cup with both hands, sips, then smiles"), including small natural behaviour such as a glance or
  a breath, and what stays untouched>. END: <the last frame, in the same terms as START>."
  Scenes in the same location at the same time of day use the same light words and keep everyone's outfit, unless
  the story changes it. Keep each person on the same side of the frame within a sequence.
{objects}
  Vary shot sizes between sequences (wide to establish, then medium, then a close detail) so the edit has rhythm,
  unless a rule above fixes the camera. Refer to the character as "the character" (or the cast by their names);
  do NOT re-describe the character, the location, the world or the style (they are added automatically). Keep the
  time of day and weather progressing logically from scene to scene. No on-screen text, captions, logos or watermarks.
- "continues": true when this shot continues the previous one in the same place and moment (the app then starts
  this clip from the last frame of the previous clip), false when the location or time changes. Group the story
  into sequences of continuous shots per location; the first scene is always false. A continuing shot starts
  exactly where the previous one ended: its START repeats the previous END word for word, and its first frame IS the
  previous clip's last frame, so it keeps that shot size, camera angle and the characters' screen positions; the
  framing may only change through camera movement during the shot (a slow push-in, a pan or arc toward the other
  person). A cut to another angle (a close-up, a reverse, an over-the-shoulder) is a new shot with continues false. Steps of one lesson or song at the same spot, including the closing shot, which shows the objects exactly
  as the last step left them, all stay continuous with a fixed camera ("the camera
  stays still"): no close-ups, no zooms or push-ins and no view from the other side, which flip the room and push
  the objects out of frame.
  RULE: within one location and moment, every scene after the first one there continues (continues: true). A shot
  that does not continue is drawn from text alone, so faces, clothes and the room change at every such cut. Reach
  close-ups, inserts and reactions by moving the camera during a continuing shot (a slow push-in, an arc, a pan, a
  person stepping closer), never by cutting. continues is false ONLY when the location or the time changes, or at an
  intentional round reset (such as clearing the table between Round 1 and Round 2). NEVER set continues: false
  mid-lesson just because four scenes passed — inside a locked-camera lesson round, EVERY scene continues (continues: true).
- "narration": voice-over spoken during the scene, in {language}, as the genre's voice-over describes. At most
  {words} words per scene ({wps} words per second of duration). May be empty for purely visual moments.
- "duration": seconds, integer between {min_s} and {max_s}.
Total duration should be close to {target} seconds (never above {limit}). Aspect ratio: {aspect}.
Also write "music_prompt": an English prompt for an AI music generator (background score for this video) in the
genre's music style: genre, mood, tempo in BPM, main instruments, "instrumental, no vocals", the exact total length
of the video (e.g. "full length 3:00"), and a short structure that follows the story beats with timestamps (e.g.
"0:00-0:20 calm intro, 0:20-1:30 rising tension, ... 2:45-3:00 gentle outro with a soft fade-out ending").
If the idea asks for a song, lyrics, a sing-along or movements to music, the narration of each scene is the sung
lyric for that scene instead of a voice-over: short rhythmic lines that carry the beat (the counting words, the
names), a repeated catchy chorus line, and the visual_prompt shows the character doing exactly what the words
say, moving on the beat. {song}
The title must state the promise (e.g. "Ayo Berhitung 1 sampai 5 dengan Apel"), in {language}.
Reply with JSON only, no prose, no markdown:
{{"title": "...", "genre": "...", "concept": {{"promise": "...", "beats": ["..."]}}, {series_json}"music_prompt": "...",
"bible": {{"character": "...", "world": "...", "locations": [{{"name": "...", "look": "..."}}], "style": "..."}},
"scenes": [{{"location": "...", "visual_prompt": "...", "continues": false, "narration": "...", "duration": 5}}]}}"""

# Videos that show counts or facts on screen (kids learning, explainers; ``auto`` may pick one).
_TEACHING = """Make the promise VISIBLE in every scene, not only spoken: the visual_prompt names the exact objects and how many
there are. For learning videos match the scope to the video duration with brisk, engaging pacing — never stretch 3-4 items
across a 2-3 minute video with empty stalling! Aim for roughly 12-18 seconds per taught item (e.g. a 60s video teaches 3-5
items; a 180s video teaches 8-12 items or 2-3 clear thematic rounds/sets where the table clears cleanly between rounds).
At most 1-2 intro scenes (<= 12s total) before the first lesson item appears, and 1-2 closing/recap scenes at the end.
NEVER leave an empty table for 3+ consecutive scenes and NEVER stall for 3+ consecutive scenes showing the exact same
unchanged tabletop with no new object or visual beat. Show a count as a state of the scene, because video models render
that reliably: exactly that many objects are on screen (counting 3 = exactly three apples on the table), and in a
continuing shot the teacher or character adds just one more object. NEVER ask for a number of raised fingers, hand signs,
or touching an object by its position ("the third from the left"): video models get these wrong and usually show an open
waving hand. Keep counted objects clear, large, well-spaced, and clearly separated; never rely on on-screen numbers or text."""

# Seen live (project 19, 2026-11-27): "hands in laps" with no seat made the video model invent seats or
# sit a child on the basket stool; a row starting at the far end of a long table from the basket made the
# teacher stretch or slide along it; a child next to the basket stool stood in front of the basket.
_OBJECTS = """  Counted objects: START says "exactly three large red apples in a row on the table"; ACTION brings
  exactly one more from a named place and says the others do not move; END says "exactly four ...". The count in END must
  equal the count in START plus what ACTION adds. All counted objects are identical: the same size, shape and ONE
  named colour, written word for word the same in every shot (e.g. "large bright-red balls"); never multicoloured,
  mixed colours, or "bright" without a colour. {counting} Each object is set down gently and stays perfectly still
  where it is put: never rolled, bounced, tossed, juggled or made to jump (round objects such as balls roll and
  multiply on screen); prefer objects that cannot roll (apples, blocks, stars) unless the user names the object, and
  then say it "rests still". The hands then leave the objects alone until END
  while the characters keep moving naturally to the beat, so the action lasts to the last frame. The named place is a story object too:
  a deep, solid, opaque container (e.g. "a deep solid opaque woven basket") whose rim is high enough that the remaining
  objects inside stay hidden below the rim — never a wire or see-through basket, never a low shallow rim showing a
  specific count of objects piled inside (visible piles inside containers flicker and glitch between clips). Put it
  BESIDE the surface the row is on, never on it (e.g. "on a low stool touching the right end of the table"), with nobody
  in front of it, never behind a person or at the edge of the frame, so the whole surface stays free for the row, and
  always write it with its full location (never a shorthand like "right-end basket"). START and END of every shot in the
  sequence keep the container in view at that fixed spot, and state the EXACT count on the table (never state a visible
  count inside the opaque container; only the objects placed on the table are counted).
  Camera POV for teaching/counting sequences: when the user's idea spells out its own camera plan (e.g. "elevated
  high-angle shot for each round, clean cut back to a front wide shot"), follow that plan exactly, shot for shot, with
  every person on the same side of the table in every angle; the defaults below are only for ideas that name no
  camera angles. When placing up to 4-5 objects per round (or when the user asks for one
  locked camera for 100% character consistency), keep ONE single locked-off front wide shot from the opening through
  the closing celebration (continues: true across the whole round; continues: false ONLY for a clean bare-table reset
  between rounds) so faces, hair, clothes, and the room stay 100% identical with zero angle cuts. Only use a 3-part
  high-angle cut (wide opening -> 45-60 degree elevated high-angle -> wide closing) when 6 to 10 objects must all sit
  on the tabletop at the same time in two rows of 5. Do not kneel or hug mid-count — keep celebrations for the
  closing shot only. ACTION says the hand takes each object from the container AND places it on the table in the SAME
  scene ("reaches into the basket, takes one apple from the basket, places it ..."): NEVER split "reach into basket"
  and "place on table" across two separate scenes (splitting causes objects to pop in or teleport between clips). Always
  name the object, and END is the pose ACTION finishes in, the same pose in every shot of the sequence (e.g. hands
  withdrawn / lowered). CRITICAL SPATIAL RULE: ALWAYS use camera/viewer coordinates ("screen-left", "screen-right") —
  NEVER ambiguous character-relative "left/right" when a teacher faces the camera (her left is screen-right, which
  causes objects to jump to the wrong side!). Name each new object's exact spot in screen coordinates ("directly to the
  screen-left of the red apple"), and in BOTH START and END list all objects currently on the table in exact "from
  screen-left to screen-right" order so no existing object ever slides, swaps, or teleports. The first shot of
  a sequence gives every person's exact screen-left to screen-right place and pose (keeping everyone on the same side
  of the table across wide and high-angle shots!), and nobody stands between the camera and the objects or
  the container. Everyone stands unless the location names a seat for them: never "hands in laps", "sitting" or "sit
  up" without a named chair or bench; a standing child rests both hands on the table edge. The one who places stands
  behind the surface right next to the container, within one arm's reach of it, and the row starts on the surface
  directly in front of that person (toward screen-right, near the basket) and grows AWAY from the container toward
  screen-left, so every take-and-place is one short reach without a step: the basket on a low stool touching the
  screen-right end of the table, the teacher standing behind the table's screen-right half next to it, the first object
  directly in front of her and each next one directly to the screen-left of the one before. Nobody stands at the container's end of the surface: the others stand at the other end or
  behind the far part of the row, turned three-quarters toward the camera, so the container is never hidden. When
  the idea asks the others to count along, they show it only by singing each number with the song, nodding and
  looking at the newest object as it lands, never by pointing, touching the objects or raising fingers. The first
  shot of a counting sequence leaves visible empty space, in the frame and on the surface, for the final count ("the
  tabletop is bare"), and ACTION names the free spot for each new object, each one a finger's width from the one
  before so the whole row stays within reach. Describe that space only as bare surface: never name the objects that
  will fill it or their final count ("room for five apples"), because the video model draws every object a shot
  names, right away."""

# Direction craft for told stories (drama, horror, comedy, ads ...). Kids/explainer shots keep their own
# locked-camera rules, so this block is left out for them.
_STORY_CRAFT = """{when}Direct every shot like a camera crew, in concrete terms the video model can execute:
- Camera: name the camera height (eye level, low angle, high angle), the shot size, the lens feel (wide 24mm close
  to the subject, normal 35-50mm, 85mm tele with a soft background) and ONE movement with a reason and a speed (a slow
  push-in as a decision lands, a handheld follow as someone walks, locked-off for a held look).
- Physical cause: every movement has a cause and a visible reaction: wind pushes hair and cloth one way, a step
  lands with weight, a slammed door shakes the frame, rain beads on glass, light flickers from a real source.
- Show feelings as behaviour the camera sees (a jaw tightens, hands stop, a breath is held), never as words like "sad".
- Hide what video models break: keep hands on simple actions, film fast action in a medium-wide shot, turn a face
  away or use a back view for a quick head turn, and never let more than four people overlap.
- Concrete words only: never praise such as "epic", "stunning", "breathtaking", "4K" or "masterpiece"; describe
  what is seen.
- The first scene opens inside the action or on a striking image in its first second; the last scene ends on one
  clear image (the payoff or the cliffhanger). A quiet held shot before a payoff makes it land.
"""

_EDIT = """You edit an existing video storyboard. Apply the user's instruction and return the COMPLETE
updated storyboard in the same JSON format, including "concept" and "bible". Keep the concept's promise unless
the instruction changes what the video is about. Keep unchanged scenes exactly as they are (same
text, same "location" and same "continues"), so only the scenes that really change get regenerated. Keep the bible
word for word unless the instruction explicitly changes the character, a location, the world or the style. Same rules
as before: visual_prompt in English without re-describing the bible, narration in {language}, duration integer
between {min_s} and {max_s}, JSON only."""

BIBLE_KEYS = ("character", "world", "style", "locations")
LOCATION_NAME_MAX = 80
LOCATIONS_MAX = 4000  # all locations of a project, "Name: look" per line


CHARACTER_MAX = 1600  # a cast of up to four; the clip prompt only carries the people a shot names
_CAST_RE = re.compile(r"(?:^|(?<=[.\n])\s*)([A-Z][\w'\u2019-]+(?: [A-Z][\w'\u2019-]+){0,2}):\s")


def cast_entries(character: str) -> list[tuple[str, str]]:
    """``[(name, "Name: traits")]`` of a cast written as "Name: ..." entries;
    empty for a single character written without a name."""
    text = (character or "").strip()
    found = list(_CAST_RE.finditer(text))
    if len(found) < 2:
        return []
    out = []
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        out.append((m.group(1), " ".join(text[m.start():end].split()).strip()))
    return out


def cast_for_shot(character: str, shot: str) -> str:
    """The cast entries of the people a shot names (all of them when it names
    nobody), so a clip is not told about people it must not show."""
    entries = cast_entries(character)
    named = [entry for name, entry in entries if re.search(rf"\b{re.escape(name.split()[0])}\b", shot or "")]
    if not entries or not named:
        return (character or "").strip()
    return " ".join(e.rstrip(".") + "." for e in named).rstrip(".")


def locations_text(raw) -> str:
    """The bible's locations as stored and edited: one "Name: look" per line.
    Accepts the planner's list of ``{"name", "look"}`` or text already in that form."""
    if isinstance(raw, str):
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
    elif isinstance(raw, list):
        lines = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = " ".join(str(item.get("name") or "").split())[:LOCATION_NAME_MAX].replace(":", " ")
            look = " ".join(str(item.get("look") or item.get("description") or "").split())
            if name and look:
                lines.append(f"{name}: {look}")
    else:
        lines = []
    return "\n".join(lines)[:LOCATIONS_MAX]


def parse_locations(text: str) -> dict[str, tuple[str, str]]:
    """``lower-case name → (name, look)`` from the stored locations text."""
    out = {}
    for line in (text or "").splitlines():
        name, sep, look = line.partition(":")
        if sep and name.strip() and look.strip():
            out[name.strip().lower()] = (name.strip(), look.strip())
    return out


def location_look(options: dict, name: str) -> tuple[str, str] | None:
    """The bible entry of a scene's location (``None``: unknown or no location)."""
    key = (name or "").strip().lower()
    return parse_locations(options.get("bible_locations") or "").get(key) if key else None


def merge_locations(old: str, new: str) -> str:
    """Locations kept word for word across episodes: entries already stored win,
    places new to this episode are added."""
    known = parse_locations(old)
    lines = [line for line in (old or "").splitlines() if line.strip()]
    for key, (name, look) in parse_locations(new).items():
        if key not in known:
            lines.append(f"{name}: {look}")
    return "\n".join(lines)[:LOCATIONS_MAX]


def series_outline(raw) -> dict:
    """The season the planner wrote for a series: logline plus one entry per
    episode (title, phase, summary, cliffhanger). Empty when there is none."""
    if not isinstance(raw, dict):
        return {}
    episodes = []
    for item in raw.get("episodes") if isinstance(raw.get("episodes"), list) else []:
        if not isinstance(item, dict) or not str(item.get("summary") or "").strip():
            continue
        phase = str(item.get("phase") or "").strip().lower()
        episodes.append({"title": str(item.get("title") or "").strip()[:120],
                         "phase": phase if phase in genres.SEASON_PHASES else "",
                         "summary": str(item.get("summary") or "").strip()[:600],
                         "cliffhanger": str(item.get("cliffhanger") or "").strip()[:300]})
    if not episodes:
        return {}
    return {"logline": str(raw.get("logline") or "").strip()[:400], "episodes": episodes[:SERIES_MAX_EPISODES]}


SERIES_MAX_EPISODES = 30


# Added to every clip: what separates a filmed shot from typical AI video.
# Never dropped for a prompt limit: seen live, a trimmed prompt without it gave apples that changed shape and colour.
SHOT_STABLE = ("Faces, hands and objects keep their shape, size, colour and exact screen position from first to last "
               "frame, with no morphing, sliding, swapping or flicker; counts change only by what the action adds or removes.")
# Never dropped either: seen live, "gently" in the rules gave floaty, slow-motion looking clips.
REAL_TIME = ("Everything moves at natural real-time speed with lively timing: never slow motion, no floaty or dragged "
             "movement.")
SHOT_CRAFT = ("Professional production: one continuous take with no cuts, believable weight and timing in every "
              "movement, smooth motivated camera work, steady light and exposure. Each object the action adds is brought in and placed once, "
              "never repeated, exactly at the spot the action names; a row only grows on the side the action says. After "
              "the last placing no further object enters the frame, none is stacked unless the shot says so, none "
              "rolls, bounces or slides after it is set down, and the objects stay exactly as they are until the last frame. Every object and container named in the shot "
              "stays in view in its place.")
# Story genres place no counted objects: the same craft without the placing rules.
SHOT_CRAFT_STORY = ("Professional production: one continuous take with no cuts, believable weight and timing in every "
                    "movement, smooth motivated camera work, steady light and exposure, real restrained acting. Props "
                    "stay where they are unless the action moves them, and the room keeps its layout.")
ONE_AT_A_TIME = ("The objects are placed strictly one after another: each one is taken, set down at its spot and let "
                 "go, and the hands come back before the next one is taken. Never two objects in the hands or in the "
                 "air at once, and none appears without being carried in.")
# Seen live: placings landed 1-6 s after their sung number when the hand only set off on it.
# Seen live: "already taking the next object" without a limit made the hand fetch one more after the last placing.
SONG_REACH = ("Each placing the action names is timed to land ON its sung number: for those placings only, the hand "
              "already takes the object from its place just before the number is sung, so it touches down as the "
              "number is sung, never later. Each take-and-place is one quick, natural movement of about one second. "
              "After the last placing the action names, the hands never go back to the place the objects come from "
              "and no further object is taken.")
SONG_PLACING = ("Each object is set down as the number it brings the count to is sung, one object per sung number, and "
                "none at any other time. After the last placing the hands stay off the objects and the characters keep "
                "singing and bobbing to the beat until the last frame, never freezing.")
# Seen live (muse, 20k-char prompt read to the end): the name of the place came out as a poster
# with "Kelas Cerah" on it, so the clip never gets the name and every kind of lettering is ruled out.
NO_TEXT = ("No on-screen text, captions or watermarks, and no readable letters, words or numbers anywhere in the "
           "scene: no signs, posters, labels or name boards with writing; the room has no name written on it.")
# Seen live (muse, 2026-11-27): the framing still jumped in the first second and drifted while the hand
# reached, so the first frame's framing is named as the one to keep.
CAMERA_LOCK = ("Static locked-off shot: no pan, tilt, zoom, push-in, pull-back or drift; the walls, windows and "
               "table edges keep the same position in the frame from the first to the last frame. The framing of the "
               "first frame is the framing of the whole clip: no reframing in the first second, and the viewpoint does "
               "not follow a hand, an object or a person.")
_STILL_CAMERA_RE = re.compile(r"\b(locked[- ]off|camera (?:stays )?still|fixed (?:camera|[\w-]* ?shot)|static camera)\b", re.I)
ENDING_SHOT = ("The last frame is supplied as well: the action ends exactly on it, with every object where it "
               "shows it; move naturally from the first image to the last one, and keep everyone moving at natural speed "
               "until the very last frame instead of stopping early to wait for it.")
SEEDED_SHOT = ("Start exactly on the supplied image and continue it: same framing, camera side, room and characters' "
               "positions. Every object in the image stays frozen in its exact spot and screen left-to-right order; "
               "nothing slides, swaps, disappears or resets. Movement picks up smoothly without a blink or twitch.")


_SHOT_RE = re.compile(r"\bSTART:\s*.*?\s*(?=\bACTION:)", re.S)
_END_RE = re.compile(r"\bEND:\s*(.*)$", re.S)


_ACTION_RE = re.compile(r"\bACTION:\s*(.*?)\s*(?=\bEND:)", re.S)
_SOURCE_RE = re.compile(
    r"\b(?:"
    r"(?:lifts?|takes?|picks?|pulls?|grabs?|brings?|draws?)\b[^.;]*?\bfrom"
    r"|reaches?\b(?:\s+[a-z-]+){0,2}\s+into"
    r"(?=(?:(?!\b(?:places?|puts?|sets?)\b)[^;.])*?\b(?:lifts?|takes?|picks?|pulls?|grabs?|brings?|draws?)\b"
    r"(?!(?:(?!\b(?:places?|puts?|sets?)\b)[^;.])*?\bfrom\b))"
    r")\s+(?:(?:a|an|the)\s+)?"
    r"(?:same\s+)?([a-z][a-z -]*?)( (?:at|on|in|beside|near|by|under|behind) [^,;.]+?)?"
    r"(?=\s+(?:and|then|while|before|after|as|into|onto|to|with|using)\b|[,;.]|$)", re.I)


_FUTURE_ROOM_RE = re.compile(
    r"\b(?:room|space)\s+for\s+(?:(?:the|all|up to|exactly)\s+)?(?:\d+|" + "|".join(
        "one two three four five six seven eight nine ten eleven twelve more new remaining future later other "
        "additional extra".split()) + r")\b(?:\s+[a-z-]+){0,2}?\s+[a-z-]+s\b", re.I)


def drop_place_names(options: dict, shot: str) -> str:
    """The shot without the names of the bible's locations. Seen live (muse,
    2026-11-27): a place name in the prompt came out as a sign on the wall; the
    planner also opens shots with it ("Ruang Kelas Ceria, counting table; ...")."""
    for _, (name, _look) in parse_locations(options.get("bible_locations") or "").items():
        shot = re.sub(rf"\b{re.escape(name)}\b\s*[,:;]?\s*", "", shot)
    return shot.strip()


def drop_future_objects(shot: str) -> str:
    """"leave room for five apples" names objects that are not there yet, and the
    video model draws every object it reads at once (seen live: three apples too
    many in the first shot, carried into every seeded shot after it)."""
    return _FUTURE_ROOM_RE.sub("empty space", shot)


def _is_placed(text: str, word: str) -> bool:
    """Whether the text says where the object is, not only that it exists."""
    return re.search(rf"\b{re.escape(word)}\b[^.;,]*\b(?:on|at|beside|near|under|behind|front|left|right|corner|stays in clear view)\b", text, re.I) is not None


def keep_sources(scenes: list[dict]) -> None:
    """A place the action takes objects from must stay in START and END of its
    sequence: left out of them, the model drops it mid clip and the next clip's
    seed frame no longer has it."""
    sources: dict[str, str] = {}
    for scene in scenes:
        if not scene.get("continues"):
            sources = {}
        text = scene["visual_prompt"]
        action, start = _ACTION_RE.search(text), _SHOT_RE.search(text)
        end = _END_RE.search(text)
        if not (action and start and end):
            continue
        for found in _SOURCE_RE.finditer(action.group(1)):
            sources.setdefault(found.group(1).split()[-1].lower(), f"{found.group(1)}{found.group(2) or ''}")
        for word, place in sources.items():
            spot = "" if " " in place else ", closest to the camera"
            note = f"The {place} stays in clear view{spot}, unmoved."
            if not _is_placed(end.group(1), word):
                text = f"{text.rstrip()} {note}"
            if not _is_placed(start.group(0), word):
                text = f"{text[:start.end()].rstrip()} {note} {text[start.end():]}"
            start, end = _SHOT_RE.search(text), _END_RE.search(text)
        scene["visual_prompt"] = text


_NUMBERS = {w: i + 1 for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split())}
# verbs that follow a singular object ("one balloon rests still"), never the counted noun
_STATE_VERBS = r"(?:rests|sits|stands|lies|stays|remains|is|was|has|hangs|floats|waits|looks)"
_COUNT_RE = re.compile(r"\bexactly (\d+|" + "|".join(_NUMBERS) + r") (?:(?!" + _STATE_VERBS + r"\b)[a-z-]+ ){0,4}?"
                       r"(?!" + _STATE_VERBS + r"\b)([a-z]+s)\b", re.I)
_KEPT_RE = re.compile(r"\bThe ([a-z][a-z -]*?)(?: (?:at|on|in|beside|near|by|under|behind) [^;.]*?)? stays in clear view", re.I)
_LEFT_IN_RE = re.compile(r"\bexactly \w+(?: more)? in (?:(?:a|an|the) )?(?:[a-z-]+ )*?([a-z]+)\b"
                         r"(?=\s+(?:at|on|in|beside|near|by|under|behind|front|rear|back|left|right)\b|[,;.]|$)"
                         r"|\b(?!(?:the|a|an|its|their|his|her|is|are|now|stays|remains|left|sits|lies|stands|be|hands?|"
                         r"arms?|palms?|mouths?|completely|"
                         r"totally|fully|entirely|almost|still|already|nearly|quite)\b)([a-z]+) empty\b", re.I)


_IN_CONTAINER_RE = re.compile(r"\s+(?:in|inside|within)\s+(?:(?:a|an|the)\s+)?"
                              r"(?!(?:[\w-]+\s+){0,2}(?:rows?|lines?|columns?|circles?|groups?|pairs?)\b)", re.I)


_CONTAINER_NAME_RE = re.compile(r"\s+(?:in|inside|within)\s+(?:(?:a|an|the)\s+)?(?:[a-z-]+\s+)*?([a-z]+)\b"
                                r"(?=\s+(?:at|on|in|beside|near|by|under|behind)\b|\s*[,;.]|\s*$)", re.I)


_ONE_RE = re.compile(r"\bexactly (?:one|1|a single) (?:[a-z-]+ ){0,3}?([a-z]+[^s\W])\b"
                     r"(?=\s+(?:on|in|at|beside|near|by|under|behind|to|lies|sits|stands|rests|stays|remains|hangs)\b"
                     r"|\s*[,;.]|\s*$)", re.I)


_HELD_RE = re.compile(r"\bexactly (\d+|" + "|".join(_NUMBERS) + r")(?: more)? in (?:(?:a|an|the) )?(?:[a-z-]+ )*?([a-z]+)\b"
                      r"(?=\s+(?:at|on|in|beside|near|by|under|behind|front|rear|back|left|right)\b|\s*[,;.]|\s*$)", re.I)


# the head noun may carry adjectives: "the low open woven basket on a stool touching the
# right end of the table is empty" empties the basket, never the table
_NOW_EMPTY_RE = re.compile(r"\b(?:the|a|an) (?:[a-z-]+ ){0,5}?([a-z]+)\b(?: (?:on|at|in|by|near|beside|touching)\b[^.;]*?)?"
                           r",?\s+(?:is|stays|remains|now|left) empty\b", re.I)


def _number(word: str) -> int | None:
    return int(word) if word.isdigit() else _NUMBERS.get(word.lower())


_NOT_CONTAINERS = {"layer", "layers", "row", "rows", "line", "lines", "column", "columns", "circle", "circles",
                   "group", "groups", "pair", "pairs", "hand", "hands", "air", "view", "frame", "front", "back",
                   "rear", "left", "right", "top", "bottom", "side", "sides", "background", "foreground",
                   "middle", "center", "centre", "place", "spot", "order", "turn"}
_PLACE_STOP = r"(?:on|at|by|near|beside|under|behind|touching|next|against|is|stays|remains|holding|holds)"
_INSIDE_RE = re.compile(r"\b(?:in|inside|within)\s+(?:[a-z\u2019'-]+\s+){0,8}?([a-z]+)(?=\s+" + _PLACE_STOP
                        + r"\b|\s*,|\s*$)", re.I)
_CLAUSE_HEAD_RE = re.compile(r"^\s*(?:and\s+)?(?:(?:a|an|the)\s+)?(?:[a-z\u2019'-]+\s+){0,5}?([a-z]+)(?=\s+"
                             + _PLACE_STOP + r"\b|\s*,)", re.I)
_CLAUSE_EMPTY_RE = re.compile(r"\b(?:is|stays|remains|now|left|lies|sits|stands)\s+empty\b|\bholding\s+(?:zero|no)\b",
                              re.I)
_EXACT_RE = re.compile(r"\bexactly (\d+|" + "|".join(_NUMBERS) + r")\b", re.I)
# "eight large red balls remain in the woven basket" (no second "exactly" after a comma)
_REMAIN_IN_RE = re.compile(r"\b(\d+|" + "|".join(_NUMBERS) + r") (?:(?!" + _STATE_VERBS + r"\b)[a-z-]+ ){0,4}?"
                           r"(?!" + _STATE_VERBS + r"\b)([a-z]+s)\s+(?:remain|rest|stay|sit|lie|are left)\b", re.I)
_SUBCLAUSE_RE = re.compile(r"[;.]|,\s+(?:and|while)\b", re.I)
# Where one count's words end: a new clause, a new count, or an "and" that starts a
# new object ("and a basket"); "red, yellow and blue" stays a colour list, so the
# "in a basket" after it still belongs to the count.
_COUNT_END_RE = re.compile(r"[;.]|\bexactly\b|\band\b(?=\s+(?:the|a|an|its|their|his|her|\d+|"
                           + "|".join(_NUMBERS) + r")\b)", re.I)


def _container_of(text: str) -> str | None:
    """The container a clause puts its objects in ("... in one layer inside a low
    open woven basket on a stool" → basket); rows and layers are no containers, nor
    is what follows one ("in a row starting at the far left" → none, not "starting")."""
    found = []
    for m in _INSIDE_RE.finditer(text):
        tail = re.split(r"\b(?:in|inside|within)\b", m.group(0), flags=re.I)[-1]
        if not any(w in _NOT_CONTAINERS for w in tail.lower().split()):
            found.append(m.group(1).lower())
    return found[-1] if found else None


def _clause_counts(state: str, inside: dict, held: list) -> str:
    """Container counts written the way planners write them in full sentences:
    "exactly three remain fully visible inside the basket", "and eight large red
    balls remain in the woven basket", "the basket on the stool is empty"."""
    noun = ""
    for clause in _SUBCLAUSE_RE.split(state):
        exact = _EXACT_RE.search(clause)
        if exact:
            rest = _COUNT_END_RE.split(clause[exact.end():], maxsplit=1)[0]
            place = _container_of(rest)
            if place:
                inside.setdefault(place, _number(exact.group(1)))
                held.append(place)
        for m in _REMAIN_IN_RE.finditer(clause):
            rest = _COUNT_END_RE.split(clause[m.end():], maxsplit=1)[0]
            place = _container_of(rest)
            if place:
                inside.setdefault(place, _number(m.group(1)))
                held.append(place)
                noun = noun or m.group(2).lower()
        if _CLAUSE_EMPTY_RE.search(clause):
            m = _NOW_EMPTY_RE.search(clause)
            if m and m.group(1).lower() not in _NOT_CONTAINERS:
                inside.setdefault(m.group(1).lower(), 0)
                held.append(m.group(1).lower())
                continue
            head = _CLAUSE_HEAD_RE.match(clause)
            if head and head.group(1).lower() not in _NOT_CONTAINERS:
                inside.setdefault(head.group(1).lower(), 0)
                held.append(head.group(1).lower())
    return noun


def _state_checks(state: str, action: str = "") -> dict | None:
    # "exactly five apples in a basket" counts what a container holds, not what lies in view
    count, held, inside, held_noun = None, [], {}, ""
    for m in _COUNT_RE.finditer(state):
        rest = _COUNT_END_RE.split(state[m.end():], maxsplit=1)[0]  # this count's own words
        name = _CONTAINER_NAME_RE.match(state[m.end():]) if _IN_CONTAINER_RE.match(state[m.end():]) else None
        # "balls in one layer in a low open woven basket": the layer is how they lie, the basket holds them
        place = (name.group(1).lower() if name and name.group(1).lower() not in _NOT_CONTAINERS
                 else _container_of(rest))
        if not place:
            count = count or m
            continue
        held.append(place)
        inside[place] = _number(m.group(1))
        held_noun = held_noun or m.group(2).lower()
    for m in _HELD_RE.finditer(state):  # "exactly three in the tray"
        inside.setdefault(m.group(2).lower(), _number(m.group(1)))
    for m in _LEFT_IN_RE.finditer(state):  # "tray empty"
        if m.group(2):
            inside.setdefault(m.group(2).lower(), 0)
    for clause in _SUBCLAUSE_RE.split(state):
        for m in _NOW_EMPTY_RE.finditer(clause):  # "the tray on the table, nearest camera, is empty"
            if m.group(1).lower() not in _NOT_CONTAINERS:
                inside.setdefault(m.group(1).lower(), 0)
                held.append(m.group(1).lower())
    clause_noun = _clause_counts(state, inside, held)
    held_noun = held_noun or clause_noun
    words = [m.group(1).split()[-1].lower() for m in _SOURCE_RE.finditer(action)] if action else []
    words += [m.group(1).split()[-1].lower() for m in _KEPT_RE.finditer(state)]
    words += [(m.group(1) or m.group(2)).lower() for m in _LEFT_IN_RE.finditer(state)] + held
    number = count and (int(count.group(1)) if count.group(1).isdigit() else _NUMBERS[count.group(1).lower()])
    noun = count.group(2).lower() if count else ""
    if not count:  # "exactly one large red apple on the table": a single object is counted too
        single = next((m for m in _ONE_RE.finditer(state) if not _IN_CONTAINER_RE.match(state[m.end():])), None)
        if single:
            number, noun = 1, single.group(1).lower() + "s"
    if not (number or words):
        return None
    checks = {"count": number or None, "noun": noun, "visible": list(dict.fromkeys(words))}
    inside = {k: v for k, v in inside.items() if v is not None}
    if inside:
        checks["held"], checks["held_noun"] = inside, noun or held_noun or "objects"
    return checks


# "exactly three figurines: one solid matte-orange tiger figurine, one ... and one ... figurine"
_KIND_LIST_RE = re.compile(r"\bexactly (\d+|" + "|".join(_NUMBERS) + r") ([a-z-]+):\s*([^.;]+)", re.I)
_KIND_ITEM_RE = re.compile(r"^(?:and )?(?:one|a|an|1) ((?:[a-z-]+ ){0,5}?)([a-z-]+)$", re.I)
def _row_kinds(state: str) -> list[tuple[str, str, int]] | None:
    """``(kind, description, count)`` of a row that names each object, e.g. a row of
    different animal figurines. Seen live (project 24, scenes 17-22): the count came
    out right while a tiger turned into a second elephant, so the count check passed
    and every later shot started from the wrong animals. ``None`` when the row does
    not name its objects one by one or the names do not add up to its count."""
    m = _KIND_LIST_RE.search(state)
    if not m:
        return None
    total = _number(m.group(1))
    noun = m.group(2).lower()
    one = _singular(noun)
    kinds: dict[str, list] = {}
    for part in re.split(r",\s*(?:and\s+)?|\s+and\s+", m.group(3).strip()):
        part = re.sub(rf"\s+{re.escape(one)}s?$", "", part.strip().lower())
        item = _KIND_ITEM_RE.match(part)
        if not item:
            return None
        kind, desc = item.group(2), (item.group(1) + item.group(2)).strip()
        desc = re.sub(r"\b(?:solid|uniform|matte|plain)(?:-|\s+|$)", "", desc).strip()
        entry = kinds.setdefault(kind, [desc, 0])
        entry[1] += 1
    if len(kinds) < 2 or sum(n for _, n in kinds.values()) != total:
        return None
    return [(kind, desc, n) for kind, (desc, n) in kinds.items()]
def row_kinds(visual_prompt: str) -> list[tuple[str, str, int]] | None:
    """The named objects of the row a shot ends on (see :func:`_row_kinds`)."""
    end = _END_RE.search(visual_prompt or "")
    return _row_kinds(end.group(1)) if end else None
def end_checks(visual_prompt: str) -> dict | None:
    """What a clip's last frame must show, read from the shot's END and ACTION;
    ``None`` when the shot promises nothing that can be counted or looked for."""
    end, action = _END_RE.search(visual_prompt), _ACTION_RE.search(visual_prompt)
    if not end:
        return None
    checks = _state_checks(end.group(1), action.group(1) if action else "")
    kinds = _row_kinds(end.group(1))
    if checks and kinds and checks.get("count"):
        checks["kinds"] = kinds
    return checks


def start_checks(visual_prompt: str) -> dict | None:
    """What a shot's first frame must show, read from its START."""
    start = _SHOT_RE.search(visual_prompt or "")
    return _state_checks(start.group(0)) if start else None


def moves_objects(visual_prompt: str) -> bool:
    """Whether the shot's ACTION adds or moves counted objects onto the surface."""
    action = _ACTION_RE.search(visual_prompt or "")
    if not action:
        return False
    if _SOURCE_RE.search(action.group(1)):
        return True
    # Also catch placing steps whose ACTION omits "from the basket" (e.g. split reach/place
    # scenes like Project 24 S11/S17) where the tabletop count visibly increases from START to END.
    end = end_checks(visual_prompt)
    if end and end.get("count"):
        start = start_checks(visual_prompt)
        start_n = start["count"] if start and start.get("count") else 0
        if end["count"] > start_n and re.search(r"\b(?:places?|puts?|sets?|adds?|lays?)\b", action.group(1), re.I):
            return True
    return False


def _style_lock(options: dict) -> str:
    """Extra guard for stylized 3D animated projects so neither image edits nor
    long I2V chains drift into photorealistic / live-action human faces."""
    style = (options.get("bible_style") or "").lower()
    if any(tok in style for tok in ("3d", "animated", "cartoon", "pixar", "cgi")):
        return (" Strictly stylized 3D CGI animated cartoon character proportions, large expressive animated eyes, "
                "and smooth matte 3D shading — NEVER photorealistic or live-action human skin or faces.")
    return ""


def reframe_start_prompt(options: dict, visual_prompt: str, location: str = "", *, same_angle: bool = False) -> str:
    """Image-edit prompt that derives a new shot's first frame from an earlier
    clip in the same location, preserving exact character faces, count, outfits,
    and classroom architecture across non-continuing cuts."""
    shot = drop_place_names(options, drop_future_objects((visual_prompt or "").strip()))
    place = location_look(options, location)
    start = _SHOT_RE.search(shot)
    head = shot.split("START:")[0].strip()
    state = start.group(0).replace("START:", "", 1).strip() if start else shot
    style = (options.get("bible_style") or "").strip().rstrip(".")
    lock = _style_lock(options)
    if same_angle:
        return (
            "Edit this still frame from an animated video while keeping the EXACT same camera angle, framing, room "
            "layout, walls, windows, furniture, lighting, and EVERY character's exact count, face, hair, outfit, and "
            f"seat (do NOT add, remove, or duplicate any person). Update ONLY the poses and tabletop objects so the "
            f"frame shows exactly: {state} Keep every object's exact screen left-to-right order and position. "
            f"Same look: {style or 'unchanged'}.{lock} {NO_TEXT}"
        ).strip()
    room = f" Room layout: {place[1].rstrip('.')}." if place else ""
    return (
        f"Reframe this EXACT scene from an animated video to the new camera viewpoint: {head}.{room} Keep the EXACT "
        "same characters from the input image (exact same count of people, identical faces, hair, outfits, and seating "
        "side of the table — do NOT add, remove, swap, or duplicate any character), the exact same room walls, windows, "
        f"furniture, and warm lighting. The reframed still shows exactly: {state} Every object is clearly visible and "
        f"separated. Same look: {style or 'unchanged'}.{lock} {NO_TEXT}"
    ).strip()


def _bible_lines(options: dict) -> str:
    style = (options.get("bible_style") or "").strip().rstrip(".")
    character = (options.get("bible_character") or "").strip().rstrip(".")
    world = (options.get("bible_world") or "").strip().rstrip(".")
    return " ".join(x for x in (f"{style}." if style else "", f"Characters: {character}." if character else "",
                                f"Setting: {world}." if world else "") if x)


def start_frame_prompt(options: dict, visual_prompt: str, location: str = "") -> str:
    """Text-to-image prompt for the first frame of a shot that has no frame to start from."""
    shot = drop_place_names(options, drop_future_objects((visual_prompt or "").strip()))
    place = location_look(options, location)
    if place:  # its look only: a name in the prompt gets drawn as a sign on the wall
        shot = f"{place[1].rstrip('.')}. {shot}"
    start = _SHOT_RE.search(shot)
    head = shot.split("START:")[0].strip()
    state = start.group(0).replace("START:", "", 1).strip() if start else shot
    return (f"{_bible_lines(options)} One still frame from the video, before anything moves. Camera and place: {head} "
            f"The frame shows exactly: {state} Every counted object is clearly visible and separated, nothing in front "
            f"of it. {NO_TEXT}").strip()


def end_frame_prompt(options: dict, visual_prompt: str) -> str:
    """Image-edit instruction turning a shot's first frame into its last one."""
    shot = drop_place_names(options, drop_future_objects((visual_prompt or "").strip()))
    action, end = _ACTION_RE.search(shot), _END_RE.search(shot)
    style = (options.get("bible_style") or "").strip().rstrip(".")
    lock = _style_lock(options)
    return ("Edit this still frame from an animated video into the moment right after this action: "
            f"{action.group(1).strip() if action else ''} The edited frame shows exactly: "
            f"{end.group(1).strip() if end else ''} Keep everything else pixel-identical: exact wide camera framing, "
            "zoom level, lighting, room, every character's exact count, face, clothes and seat, and EVERY existing "
            "object already on the table MUST remain frozen in its exact pixel position and screen left-to-right order "
            "(do NOT move, slide, resize, or reorder existing objects; ONLY add the newly placed object in the open "
            f"spot named by the action). Every counted object is clearly visible and separated. Same look: "
            f"{style or 'unchanged'}.{lock} No text, captions or watermarks.")


_FINDING_COUNT_RE = re.compile(r"([a-z-]+(?: in [a-z-]+)?) (\d+), seharusnya (\d+)")
_FINDING_MISSING_RE = re.compile(r"([a-z-]+) tidak terlihat")
ZOOM_FINDING = "kamera zoom"  # the clip left the first frame's wide framing (media.framing_drift)
_FINDING_STEP_RE = re.compile(r"detik (\d+(?:\.\d+)?): ([a-z-]+) (\d+), seharusnya (\d+)")
KIND_PREFIX = "jenis"  # "jenis tiger 0, seharusnya 1": an object of the row that turned into another one
_FINDING_KIND_RE = re.compile(KIND_PREFIX + r" ([a-z-]+) (\d+), seharusnya (\d+)")
END_NOTE = "Frame terakhir"
STEP_NOTE = "Tengah clip"  # a frame between two placings of a multi-step shot


def findings_note(end_found: list[str] | None, step_found: list[str] | None = None) -> str | None:
    """The scene note for what a clip's checked frames lack (``None``: nothing)."""
    parts = []
    if end_found:
        parts.append(f"{END_NOTE}: {', '.join(end_found)}")
    if step_found:
        parts.append(f"{STEP_NOTE}: {', '.join(step_found)}")
    return " · ".join(parts)[:300] or None


def _note_sections(clip_error: str | None) -> dict[str, str]:
    sections = {}
    for part in (clip_error or "").split(" · "):
        head, _, body = part.partition(": ")
        if head in (END_NOTE, STEP_NOTE) and body:
            sections[head] = body
    return sections


def findings_of(clip_error: str | None) -> list[str]:
    """The findings a scene note lists, back as the checks wrote them."""
    sections = _note_sections(clip_error)
    body = sections.get(END_NOTE, "")
    found = [f"{KIND_PREFIX} {kind} {seen}, seharusnya {want}" for kind, seen, want in _FINDING_KIND_RE.findall(body)]
    body = _FINDING_KIND_RE.sub("", body)
    found += [f"{noun} {seen}, seharusnya {want}" for noun, seen, want in _FINDING_COUNT_RE.findall(body)]
    found += [f"{word} tidak terlihat" for word in _FINDING_MISSING_RE.findall(body)]
    found += [ZOOM_FINDING] if ZOOM_FINDING in body else []
    found += [f"detik {t}: {noun} {seen}, seharusnya {want}"
              for t, noun, seen, want in _FINDING_STEP_RE.findall(sections.get(STEP_NOTE, ""))]
    return found


def correction_note(clip_error: str | None, visual_prompt: str = "", placings=()) -> str | None:
    """The last take's findings ("apples 4, seharusnya 5") as an order for the
    next take; ``None`` when the clip had no such finding."""
    return retake_note(findings_of(clip_error), visual_prompt, placings=placings)


_ROW_RE = re.compile(r"^([a-z-]+) (\d+), seharusnya (\d+)$")
_HELD_RE_F = re.compile(r"^([a-z-]+) in ([a-z-]+) (\d+), seharusnya (\d+)$")
_MISSING_RE_F = re.compile(r"^([a-z-]+) tidak terlihat$")
_STEP_RE_F = re.compile(r"^detik (\d+(?:\.\d+)?): ([a-z-]+) (\d+), seharusnya (\d+)$")
_KIND_RE_F = re.compile(r"^" + KIND_PREFIX + r" ([a-z-]+) (\d+), seharusnya (\d+)$")


def _said(found: list[str]) -> list[str]:
    out = []
    for f in found:
        if m := _STEP_RE_F.match(f):
            out.append(f"{m.group(3)} {m.group(2)} instead of {m.group(4)} at second {float(m.group(1)):.0f}")
        elif m := _KIND_RE_F.match(f):
            out.append(f"{m.group(2)} {m.group(1)} instead of {m.group(3)}")
        elif m := _HELD_RE_F.match(f):
            out.append(f"{m.group(3)} {m.group(1)} in {m.group(2)} instead of {m.group(4)}")
        elif m := _ROW_RE.match(f):
            out.append(f"{m.group(2)} {m.group(1)} instead of {m.group(3)}")
        elif m := _MISSING_RE_F.match(f):
            out.append(f"no {m.group(1)} in view")
        elif f == ZOOM_FINDING:
            out.append("the camera zoomed in")
    return out


def frame_fix_note(found: list[str]) -> str | None:
    """What a redrawn keyframe must show, from what was wrong in the last drawing.
    Seen live (project 19): a first frame redrawn with the same prompt came back
    with 9, then 8 balls in the basket where 10 belonged."""
    said = _said(found)
    if not said:
        return None
    wants = []
    for f in found:
        if m := _HELD_RE_F.match(f):
            wants.append(f"exactly {_count_word(int(m.group(4)))} {m.group(1)} inside the {m.group(2)} "
                         f"(the last drawing had {m.group(3)})")
        elif m := _ROW_RE.match(f):
            wants.append(f"exactly {_count_word(int(m.group(3)))} {m.group(1)} lying in the row "
                         f"(the last drawing had {m.group(2)})")
        elif m := _KIND_RE_F.match(f):
            wants.append(f"exactly {_count_word(int(m.group(3)))} {m.group(1)} in the row (the last drawing had "
                         f"{m.group(2)}), every object keeping its own animal and colour")
        elif m := _MISSING_RE_F.match(f):
            wants.append(f"the {m.group(1)} fully in view")
    return (f"A previous drawing of this frame was wrong ({'; '.join(said)}). Draw it again with "
            + "; ".join(wants) + ". Count every object one by one before finishing: each one fully visible and "
            "separated, none hidden, cut off or stacked, and every container in view.")


def retake_note(found: list[str], visual_prompt: str = "", *, placings=(), seam: bool = False,
                earlier: list[list[str]] = ()) -> str | None:
    """What the next take must do differently, from what the checks saw in the last
    one: it spells out where the take went wrong and what that spot must show, and
    never rewrites the shot (people, places, camera and song stay as written).
    ``placings``: seconds from the clip's start at which each placing is due;
    ``seam``: the take did not start from its supplied first frame; ``earlier``:
    findings of the takes before the last one. ``None`` when there is nothing to fix."""
    said = _said(found)
    if not said and not seam:
        return None
    counts = row_counts(visual_prompt) if visual_prompt else None
    end = end_checks(visual_prompt) if visual_prompt else None
    noun = (counts[2] if counts else (end or {}).get("noun") or (end or {}).get("held_noun")) or "objects"
    one = _singular(noun)
    steps = (counts[1] - counts[0]) if counts else 0
    box = next(iter((end or {}).get("held") or {}), None)
    where = ""
    if box:
        stays = _stays_put(visual_prompt, box)
        if stays.startswith(f"The {box} stands "):
            where = " " + stays[len(f"The {box} stands "):].split(" for the whole clip")[0]
    fixes = []
    for f in found:
        if m := _STEP_RE_F.match(f):
            at, seen, want = float(m.group(1)), int(m.group(3)), int(m.group(4))
            if seen > want:
                fixes.append(f"At second {at:.1f} there were {seen} {noun} instead of {want}: a {one} was set down "
                             f"too early or two at once. Each {one} lands on its own sung number, never ahead of it, "
                             f"and the hands hold one {one} at a time.")
            else:
                fixes.append(f"At second {at:.1f} there were only {seen} {noun} instead of {want}: the placings ran "
                             f"late. By second {at:.1f} exactly {_count_word(want)} "
                             + (f"{one} is" if want == 1 else f"{noun} are") + " already down.")
        elif m := _HELD_RE_F.match(f):
            place, seen, want = m.group(2), int(m.group(3)), int(m.group(4))
            if steps == 0:
                fixes.append(f"The {place} showed {seen} {noun} instead of {want} (some were hidden, cut off or "
                             f"stacked behind the rim). Spread all {_count_word(want)} {noun} side by side in one "
                             f"wide shallow layer inside the {place}, angled slightly so every single {one} is clearly "
                             f"visible above the rim, with nothing taken out or added.")
            else:
                why = (f"it was refilled or {noun} came from somewhere else: every {one} placed comes out of the {place}, "
                       f"so it holds one {one} fewer after each placing" if seen > want else
                       f"{noun} vanished from it or more were taken than placed: exactly one {one} leaves the {place} "
                       f"per placing")
                fixes.append(f"The {place} ended with {seen} {noun} instead of {want}; {why}. Its {noun} lie side by side "
                             f"in one layer, each one fully visible, so the {place} visibly holds exactly "
                             f"{_count_word(want)} at the last frame.")
        elif m := _ROW_RE.match(f):
            seen, want = int(m.group(2)), int(m.group(3))
            if seen > want:
                fixes.append(f"It ended with {seen} {noun} in the row instead of {want}: {seen - want} too many. A "
                             f"{one} was doubled, appeared without being carried in, or was placed after the last "
                             "placing. "
                             + (f"In this take exactly {_count_word(steps)} placing{'s' if steps != 1 else ''} "
                                f"happen{'' if steps != 1 else 's'}, one {one} each; " if steps else "")
                             + f"after the last one the hands do not go back"
                             + (f" to the {box}" if box else "") + ", and no other " + one + " enters the frame.")
            else:
                fixes.append(f"It ended with only {seen} {noun} in the row instead of {want}: {want - seen} missing. A "
                             f"{one} vanished, was hidden or a placing was skipped. "
                             + (f"In this take each of the {_count_word(steps)} placings visibly sets down its own "
                                f"{one} and lets go; " if steps > 1 else "")
                             + f"every {one} in the row stays in view, no hand, arm or body covers it, and none "
                             "rolls away.")
            fixes.append(f"At the last frame exactly {_count_word(want)} {noun if want != 1 else one} lie in the row, "
                         "counted one by one, as END says.")
        elif m := _KIND_RE_F.match(f):
            kind, seen, want = m.group(1), int(m.group(2)), int(m.group(3))
            desc = next((d for k, d, _ in (end or {}).get("kinds") or [] if k == kind), kind)
            fixes.append(f"It ended with {seen} {kind} {noun if seen != 1 else one} instead of {want}: "
                         + (f"the {desc} {one} turned into another animal or was lost. " if seen < want else
                            f"another {one} turned into a {kind}. ")
                         + f"Every {one} keeps its own look from the moment it is placed to the last frame: it never "
                         "changes shape, colour or animal, and none is copied.")
        elif m := _MISSING_RE_F.match(f):
            word = m.group(1)
            fixes.append(f"The {word} was out of view. It stays fully in the frame for the whole clip"
                         + (where if word == box else "") + "; nobody stands, leans or reaches in front of it, and "
                         "the camera does not move.")
    if ZOOM_FINDING in found:
        fixes.append("The camera zoomed in or reframed toward the people. This take keeps the wide framing of the "
                     "first frame to the last frame: the whole table, every object and the container stay in view, "
                     "and the people stay the size they are in the first frame.")
    if seam:
        fixes.append("The take did not start from the supplied image (the framing, the people or the objects "
                     "jumped). This take starts exactly on that image and keeps its framing, people and objects from "
                     "the first frame.")
    if placings and any(_ROW_RE.match(f) or _STEP_RE_F.match(f) for f in found):
        due = "; ".join(f"the {_ORDINALS[i] if i < len(_ORDINALS) else str(i + 1) + 'th'} {one} lands at second "
                        f"{_seconds_text(t)}" for i, t in enumerate(placings))
        fixes.append(f"Timing of the placings: {due}.")
    head = (f"A previous take of this shot went wrong ({'; '.join(said)})." if said else
            "A previous take of this shot went wrong.")
    history = [s for s in (_said(f) for f in earlier) if s]
    if history:
        head += " Earlier takes: " + " | ".join("; ".join(s) for s in history) + "."
    closing = ("In this take every object is placed one at a time, exactly when its number is due, and it must end "
               "exactly as END says: no object disappears, none is added, and every place that holds objects stays in "
               "view." if steps > 0 else
               "In this take nothing is removed or added, and it must end exactly as END says: every object stays "
               "clearly visible and separated, and every place that holds objects stays in view.")
    return (f"{head} Fix only this, and keep everything else (people, places, camera, objects and song) exactly as "
            f"the shot describes: {' '.join(fixes)} {closing}")


_HELD_FINDING_RE = re.compile(r"^[a-z-]+ in [a-z-]+ \d+, seharusnya \d+$")
_ROW_FINDING_RE = re.compile(r"^[a-z-]+ \d+, seharusnya \d+$")


def blocking(found: list[str]) -> list[str]:
    """Findings worth a billed retake. What a container holds is only noted: seen
    live, models heap the objects in it and a heap is miscounted both ways."""
    return [f for f in found if not _HELD_FINDING_RE.match(f)]


def row_wrong(found: list[str]) -> bool:
    """Whether the counted row itself ended wrong (not a container, not a moment
    mid clip): the next shot would start from the wrong number or the wrong objects."""
    return any(_ROW_FINDING_RE.match(f) or _KIND_RE_F.match(f) for f in found)


def count_right(clip_error: str | None) -> bool:
    """Whether a clip's end was checked and showed the right count: no note at all,
    or end-state findings that are not about a count (e.g. "cot tidak terlihat",
    seen live for an odd container the vision model never recognised). Findings
    from the middle of the clip do not matter: the end is what is reused."""
    if not clip_error:
        return True
    sections = _note_sections(clip_error)
    if not sections:
        return False
    body = sections.get(END_NOTE, "")
    if _FINDING_KIND_RE.search(body):
        return False
    return not any(" in " not in m.group(1) for m in _FINDING_COUNT_RE.finditer(body))


# Seen live (muse, project 19, 2026-11-30): the one ball on the table split in two at 4.75 s, between
# the halfway check (3.5 s, still one) and the second sung number (5.5 s); the ball then taken from the
# basket never landed, so the end count came out right. A look just before each later placing sees it.
BEFORE_PLACING = 0.5  # seconds before a sung counting step at which the row must still hold the count before it


def step_checks(visual_prompt: str, placings: list[float], seconds: float) -> list[tuple[float, int, str]]:
    """``(second, count, noun)`` to look at between the placings of a shot that
    places several counted objects: halfway between two sung counting steps, and
    :data:`BEFORE_PLACING` before the later one when the gap leaves room, the row
    must hold the count the earlier one brought it to. Nothing to check for a
    single step, or when the song does not give one line per step."""
    counts = row_counts(visual_prompt)
    if not counts or counts[1] - counts[0] < 2 or len(placings) != counts[1] - counts[0]:
        return []
    first, _, noun = counts
    checks = []
    for i, (a, b) in enumerate(zip(placings, placings[1:])):
        mid, before = (a + b) / 2, b - BEFORE_PLACING
        for at in (mid, before) if before - mid >= 0.75 else (mid,):
            if at < seconds - 0.3:
                checks.append((round(at, 2), first + i + 1, noun))
    return checks


def step_problems(at: float, want: int, noun: str, reply: dict) -> list[str]:
    """A frame between two placings: one fewer is still fine (the hand may be a
    beat late), more means two were placed at once, two fewer means one was lost."""
    seen = reply.get("count")
    if not isinstance(seen, int) or isinstance(seen, bool) or want - 1 <= seen <= want:
        return []
    return [f"detik {at:.1f}: {noun} {seen}, seharusnya {want}"]


def sequence_checks(scenes: list[dict], scene: dict) -> dict | None:
    """``end_checks`` plus the containers of the earlier shots of its sequence:
    they are still in the room even when this shot's wording does not mention them."""
    checks = end_checks(scene["visual_prompt"]) or {"count": None, "noun": "", "visible": []}
    ordered = sorted(scenes, key=lambda s: s["idx"])
    at = next(i for i, s in enumerate(ordered) if s["idx"] == scene["idx"])
    while at > 0 and ordered[at].get("continues"):
        at -= 1
        earlier = end_checks(ordered[at]["visual_prompt"])
        checks["visible"] += [w for w in (earlier["visible"] if earlier else []) if w not in checks["visible"]]
    return checks if checks["count"] or checks["visible"] else None


def end_question(checks: dict) -> str:
    """One frame at a time on purpose: seen live, the chat model reads a single
    frame reliably but misreads the same objects in a grid of frames."""
    asks, keys = ["Look at this single video frame."], []
    if checks["count"]:
        asks.append(f"Count the {checks['noun']} lying in view (not in a hand, not inside a container).")
        keys.append('"count":0')
    for word in checks["visible"]:
        asks.append(f"Is a {word} visible anywhere, even partly?")
    if checks["visible"]:
        keys.append('"visible":{' + ",".join(f'"{word}":false' for word in checks["visible"]) + "}")
    held = checks.get("held") or {}
    for place in held:
        asks.append(f"How many {checks.get('held_noun') or 'objects'} are inside the {place}?")
    if held:
        keys.append('"held":{' + ",".join(f'"{place}":0' for place in held) + "}")
    kinds = checks.get("kinds") or []
    if kinds:
        one = _singular(checks["noun"])
        asks.append(f"Then look at each {one} in view and name what it shows. How many of them show each of: "
                    + "; ".join(f"{kind} ({desc})" for kind, desc, _ in kinds)
                    + f"? A {one} that shows something else is not counted for any of them.")
        keys.append('"kinds":{' + ",".join(f'"{kind}":0' for kind, _, _ in kinds) + "}")
    return " ".join(asks) + " Reply with JSON only: {" + ",".join(keys) + "}"


def boxes_question(noun: str, container: str | None = None) -> str:
    """Where the counted objects, the surface they lie on and their container are
    (for :mod:`rig`); boxes in the usual vision-model form, 0-1000."""
    asks = [f"Look at this single video frame. Give the bounding box of every single {noun} lying on the table "
            "or surface (not in a hand, not inside a container), one box per object, and the bounding box of the "
            "top of that table or surface."]
    keys = ['"objects":[[0,0,0,0]]', '"surface":[0,0,0,0]']
    if container:
        asks.append(f"Also the bounding box of the {container} (null when it is not visible).")
        keys.append('"container":[0,0,0,0]')
    return (" ".join(asks) + " Every box is [ymin, xmin, ymax, xmax] on a 0-1000 scale of the image. "
            "Reply with JSON only: {" + ",".join(keys) + "}")


_ROW_SIDE_RE = re.compile(r"\b(?:to the |directly |just |immediately )(left|right) of\b", re.I)


def row_side(visual_prompt: str) -> int | None:
    """The side the shot's ACTION grows its row on: -1 left, 1 right, ``None``
    when it does not say or says both."""
    action = _ACTION_RE.search(visual_prompt or "")
    sides = {m.group(1).lower() for m in _ROW_SIDE_RE.finditer(action.group(1) if action else "")}
    return (-1 if sides == {"left"} else 1) if len(sides) == 1 else None


def row_counts(visual_prompt: str) -> tuple[int, int, str] | None:
    """(count at START, count at END, noun) of a shot whose row of counted objects
    grows by at most :data:`MAX_COUNT_STEPS`; ``None`` for any other shot."""
    end = end_checks(visual_prompt)
    if not (end and end["count"]):
        return None
    start = start_checks(visual_prompt)
    if start and start["count"] and start["noun"] == end["noun"]:
        first = start["count"]
    else:  # e.g. "the tabletop is bare": one less per object the action takes from its place
        action = _ACTION_RE.search(visual_prompt or "")
        first = end["count"] - (len(_SOURCE_RE.findall(action.group(1))) if action else 0)
    return (first, end["count"], end["noun"]) if 0 <= end["count"] - first <= MAX_COUNT_STEPS else None


_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
             "eleventh", "twelfth")


def _count_word(n: int) -> str:
    return "none" if n == 0 else next((w for w, v in _NUMBERS.items() if v == n), str(n))


def _singular(noun: str) -> str:
    if re.search(r"(?:ch|sh|x|s|z)es$", noun):
        return noun[:-2]
    return noun[:-1] if noun.endswith("s") else noun


_COLOURS = ("red", "orange", "yellow", "green", "blue", "purple", "violet", "pink", "white", "black", "brown",
            "grey", "gray", "teal", "turquoise", "gold", "silver")


def _look_of(visual_prompt: str, noun: str) -> str:
    """The words a shot gives its counted objects ("large bright-red play" balls)."""
    for m in _COUNT_RE.finditer(visual_prompt or ""):
        if m.group(2).lower() == noun:
            words = visual_prompt[m.start(1) + len(m.group(1)):m.start(2)].split()
            return " ".join(words)
    return ""


def colour_rule(visual_prompt: str, noun: str) -> str:
    """Every counted object keeps one colour. Seen live (muse, 2026-11-27): balls
    planned as "large bright play balls" came out in every colour, and a red one
    turned purple a second after it was set down."""
    one = _singular(noun)
    look = _look_of(visual_prompt, noun)
    if look and any(re.search(rf"\b{c}\b", look, re.I) for c in _COLOURS):
        return (f"Every {one} is the same {look} {one}: identical size, shape and colour, and none of them ever "
                f"takes another colour.")
    return (f"Each {one} keeps exactly its own colour from the first to the last frame; no {one} changes colour, "
            f"and no two {noun} swap places.")


def count_rule(visual_prompt: str) -> str:
    """The exact tally of a counting shot after every placing, row and container
    both. Seen live (muse, 2026-11-27): with only START and END given, the basket
    still held all its balls at the end and the second ball appeared on the table
    without being taken from it. ``""`` when the shot counts nothing."""
    start, end = start_checks(visual_prompt) or {}, end_checks(visual_prompt) or {}
    held0, held1 = start.get("held") or {}, end.get("held") or {}
    box = next((k for k in held1 if k in held0), None)
    counts = row_counts(visual_prompt)
    if not counts:
        if not box or held0[box] != held1[box] or not held1[box] or moves_objects(visual_prompt):
            return ""
        noun = end.get("held_noun") or "objects"
        return (f"Exact count for the whole clip: exactly {_count_word(held1[box])} {noun} in the {box}, "
                f"spread side by side in one single layer with every single {_singular(noun)} fully visible above the "
                f"low rim, none stacked or hidden behind another; nothing is taken out of "
                f"the {box} or added to it, and no {_singular(noun)} lies anywhere else in view. "
                + _stays_put(visual_prompt, box) + " " + colour_rule(visual_prompt, noun))
    first, final, noun = counts
    if final == first:
        return ""
    one = _singular(noun)
    colour = colour_rule(visual_prompt, noun)
    if box and held0[box] - held1[box] != final - first:
        box = None  # the shot's own numbers do not add up: say nothing about the container
    def state(row: int) -> str:
        if box:
            rest = held0[box] - (row - first)
            left = f" and exactly {_count_word(rest)} in the {box}" if rest else f" and the {box} empty"
        else:
            left = ""
        here = f"exactly {_count_word(row)} {noun if row != 1 else one} in the row" if row else f"no {noun} in the row"
        return here + left
    steps = [f"after the {_ORDINALS[i] if i < len(_ORDINALS) else str(i + 1) + 'th'} placing {state(first + i + 1)}"
             for i in range(final - first)]
    rule = (f"Exact counts, step by step: at the first frame {state(first)}; " + "; ".join(steps)
            + f"; from then until the last frame {state(final)}. ")
    if box:
        rule += (f"Each {one} that joins the row is one the hand visibly lifts out of the {box}, so the {box} holds "
                 f"one {one} fewer after every placing; no {one} is ever added to the {box}, appears on its own or "
                 f"is duplicated. The {box} holds its {noun} side by side in one single layer, none on top of "
                 f"another, each one fully visible, so its count can be seen at every moment. ")
        rule += _stays_put(visual_prompt, box)
    else:
        rule += f"No {one} appears on its own or is duplicated."
    return f"{rule.strip()} {colour}"


_SUPPORT_RE = re.compile(r"\b(?:on|atop|upon)\s+(?:(?:a|an|the)\s+)?((?:[a-z-]+\s+){0,3}?(?:stool|chair|shelf|stand|"
                         r"bench|box|crate|floor|mat|rug|cart|trolley))\b", re.I)


def _box_spot(visual_prompt: str, box: str) -> tuple:
    """Where the shot's START puts the container ("on the low stool touching the
    right end of the table") and the support match; ``("", None)`` when unsaid."""
    start = _SHOT_RE.search(visual_prompt or "")
    text = start.group(0) if start else ""
    for at in re.finditer(rf"\b{re.escape(box)}\b([^;.]*)", text, re.I):  # "the basket stool" names no place
        phrase = " ".join(at.group(1).split(",")[0].split()).strip(" ,")
        found = _SUPPORT_RE.match(phrase)
        if found:
            return phrase, found
    return "", None


def _stays_put(visual_prompt: str, box: str) -> str:
    """Where the container stands for the whole clip, from the shot's START. Seen
    live (muse, 2026-11-27): the basket written "on a low stool touching the right
    end of the table" sat on the tabletop instead, and the stool stood empty."""
    where, support = _box_spot(visual_prompt, box)
    if not support:
        return (f"The {box} stays exactly where it is at the first frame for the whole clip: it is never lifted, "
                f"moved or pushed.")
    seat = support.group(1).lower().split()[-1]
    return (f"The {box} stands {where} for the whole clip, never on the table: it is never lifted, moved or pushed, "
            f"and the {seat} is never empty or left without the {box}.")


def end_problems(checks: dict, reply: dict) -> list[str]:
    """Differences between the promised end state and what was seen. A missing or
    malformed answer is no finding: only a clear mismatch may bill a retake."""
    problems = []
    seen = reply.get("count")
    if checks["count"] and isinstance(seen, int) and not isinstance(seen, bool) and seen != checks["count"]:
        problems.append(f"{checks['noun']} {seen}, seharusnya {checks['count']}")
    visible = reply.get("visible") if isinstance(reply.get("visible"), dict) else {}
    problems += [f"{word} tidak terlihat" for word in checks["visible"] if visible.get(word) is False]
    seen_held = reply.get("held") if isinstance(reply.get("held"), dict) else {}
    for place, want in (checks.get("held") or {}).items():
        got = seen_held.get(place)
        if isinstance(got, int) and not isinstance(got, bool) and got != want:
            problems.append(f"{checks.get('held_noun') or 'objects'} in {place} {got}, seharusnya {want}")
    seen_kinds = reply.get("kinds") if isinstance(reply.get("kinds"), dict) else {}
    for kind, _, want in checks.get("kinds") or []:
        got = seen_kinds.get(kind)
        if isinstance(got, int) and not isinstance(got, bool) and got != want:
            problems.append(f"{KIND_PREFIX} {kind} {got}, seharusnya {want}")
    return problems


_ANGLE_TAGS = (
    ("high", re.compile(r"\b(?:high[- ]angle|elevated|overhead|top[- ]down|bird'?s[- ]eye)\b", re.I)),
    ("low", re.compile(r"\b(?:low[- ]angle|worm'?s[- ]eye)\b", re.I)),
    ("eye", re.compile(r"\b(?:eye[- ]level|front wide|wide front)\b", re.I)),
    ("close", re.compile(r"\b(?:close[- ]?up|macro|tight shot)\b", re.I)),
    ("reverse", re.compile(r"\b(?:reverse shot|over[- ]the[- ]shoulder|ots)\b", re.I)),
)


def _framing_tags(visual_prompt: str) -> set[str]:
    """Coarse camera-angle tags from the shot preamble before START:."""
    head = (visual_prompt or "").split("START:", 1)[0].split(";", 1)[0]
    return {name for name, pattern in _ANGLE_TAGS if pattern.search(head)}


def chain_counting_shots(scenes: list[dict]) -> None:
    """Keep consecutive counting steps in the same location and camera framing
    chained (``continues=True``), even when the planner forgets the flag.
    Seen live (Project 23, scene 7): a false break mid-count forced a brand-new
    text-to-image start keyframe with starkly different lighting and contrast."""
    for prev, scene in zip(scenes, scenes[1:]):
        if scene.get("continues"):
            continue
        loc_a = (prev.get("location") or "").strip().lower()
        loc_b = (scene.get("location") or "").strip().lower()
        if loc_a and loc_b and loc_a != loc_b:
            continue
        prev_counts = row_counts(prev.get("visual_prompt") or "")
        cur_counts = row_counts(scene.get("visual_prompt") or "")
        if not (prev_counts and cur_counts):
            continue
        p_first, p_final, p_noun = prev_counts
        c_first, c_final, c_noun = cur_counts
        if not (p_final > p_first and c_final > c_first and p_noun == c_noun and c_first == p_final):
            continue
        tags_a = _framing_tags(prev.get("visual_prompt") or "")
        tags_b = _framing_tags(scene.get("visual_prompt") or "")
        if tags_a == tags_b:
            scene["continues"] = True


def link_shots(scenes: list[dict]) -> None:
    """Make every continuing shot start in the exact state the previous one ends
    in, so a lapse of the planner cannot lose an object between two clips."""
    chain_counting_shots(scenes)
    for prev, scene in zip(scenes, scenes[1:]):
        end = _END_RE.search(prev["visual_prompt"])
        if scene.get("continues") and end and _SHOT_RE.search(scene["visual_prompt"]):
            scene["visual_prompt"] = _SHOT_RE.sub(lambda _: f"START: {end.group(1).strip()} ", scene["visual_prompt"], count=1)


# Longest prompt each video model accepts (Dreamina ``max_prompt_length``, checked
# 2026-11-11). Past it Dreamina keeps Generate disabled and the clip never starts,
# so the optional guidance of a long prompt is dropped first. Unknown models: no cap.
# Longest prompt each video model reads in full; muse-web-video: checked 2026-11-27 with marker
# prompts up to 20,000 chars (the object named last still showed up). Google Flow caps at 8,000 chars.
PROMPT_LIMITS = (("seedance-2.5", 15000), ("seedance-2.0", 4000), ("muse-web-video", 20000), ("flow-", 8000))

# Drop order when a prompt is over the cap: the highest rank goes first. What the
# seed image already shows goes before the general craft rules; rank 0 always stays.
_DROP_PREVIOUS, _DROP_CAMERA, _DROP_CRAFT, _DROP_SONG_PLACING = 4, 3, 2, 1
_DROP_CAST = 3  # the cast sentence repeats what the bible says; goes with the camera rule


def prompt_limit(video_model: str) -> int | None:
    name = (video_model or "").lower()
    return next((limit for key, limit in PROMPT_LIMITS if key in name), None)


_PLACER_RE = re.compile(
    r"\b([A-Z][\w'\u2019-]+(?: [A-Z][\w'\u2019-]+)?)\s+(?:[a-z]+ly\s+)?"
    r"(?:takes|lifts|picks|grabs|brings|draws|pulls|reaches(?:\s+[a-z-]+){0,2}\s+into)\b"
)
_PRONOUNS = {"she", "he", "they", "it"}


def _placer(visual_prompt: str) -> str:
    action = _ACTION_RE.search(visual_prompt or "")
    names = [m.group(1) for m in _PLACER_RE.finditer(action.group(1))] if action else []
    return next((n for n in names if n.split()[-1].lower() not in _PRONOUNS), "the one who places them")


_SPOT_RE = re.compile(r"\b(?:places?|puts?|sets?) (?:it|the \w+|one)\s+([^,.;]+)", re.I)
REACH_SECONDS = 1.0  # a take-and-place: the hand leaves the object's place about a second before it lands
def placing_timeline(visual_prompt: str, placings=(), seconds: float | None = None) -> str:
    """The whole clip second by second for a counting shot timed to a song: each
    placing, the pause between two placings, the rest after the last one, and how
    many times the hand goes into the container. Seen live (muse, project 19): with
    a number sung every 4 s, ten takes in a row set the balls down every 2 s and
    still placed one more on the last sung number, ending one ball over."""
    counts = row_counts(visual_prompt)
    if not counts or counts[1] == counts[0] or not placings or not seconds:
        return ""
    first, final, noun = counts
    steps = final - first
    if len(placings) != steps:
        return ""
    one = _singular(noun)
    who = _placer(visual_prompt)
    end = end_checks(visual_prompt) or {}
    held = end.get("held") or {}
    box = next(iter(held), None)
    start_box = ((start_checks(visual_prompt) or {}).get("held") or {}).get(box) if box else None
    action = _ACTION_RE.search(visual_prompt or "")
    spots = [m.group(1).strip() for m in _SPOT_RE.finditer(action.group(1))] if action else []
    source = f"the {box}" if box else f"where the {noun} come from"
    beats, clock = [], 0.0
    for i, land in enumerate(float(t) for t in placings):
        take = max(clock, land - REACH_SECONDS)
        if take - clock >= 0.5:
            idle = ("stands with both hands lowered and sways to the beat" if i == 0 else
                    f"straightens up with both hands up at chest height, sings and sways; the hands stay away "
                    f"from {source}")
            beats.append(f"{_seconds_text(clock)}–{_seconds_text(take)} s: {who} {idle}")
        row = first + i + 1
        left = f", {_count_word(start_box - i - 1) if start_box - i - 1 else 'none'} in the {box}" \
            if box and start_box is not None else ""
        spot = f" {spots[i]}" if i < len(spots) else ""
        ordinal = _ORDINALS[row - 1] if row <= len(_ORDINALS) else f"{row}th"
        beats.append(f"{_seconds_text(take)} s: {who} takes ONE {one} from {source}; {_seconds_text(land)} s: sets it "
                     f"down{spot} (the {ordinal} {one}: now {_count_word(row)} {noun if row != 1 else one} in the "
                     f"row{left}) and lets go")
        clock = land
    if float(seconds) - clock >= 0.5:
        beats.append(f"{_seconds_text(clock)}–{_seconds_text(float(seconds))} s: {who} steps half a step back and "
                     f"claps or sways to the beat, both hands up at chest height; no {one} is taken")
    times = "once" if steps == 1 else "twice" if steps == 2 else f"exactly {_count_word(steps)} times"
    return (f"Timeline of this clip, second by second: " + "; ".join(beats) + ". In the whole clip the hand goes "
            f"into {source} {times} and never more: a pause between two placings is a pause, never filled with "
            f"another {one}.")


_WENT_WRONG_RE = re.compile(r"went wrong \(([^)]*)\)")
COUNT_WORDS_CAP = {i: w.upper() for w, i in _NUMBERS.items()}


def _others(options: dict, visual_prompt: str, who: str) -> list[str]:
    """The named people of the shot besides the one who places."""
    names = [name for name, _ in cast_entries(options.get("bible_character") or "") if name != who]
    named = [n for n in names if re.search(rf"\b{re.escape(n.split()[0])}\b", visual_prompt or "")]
    return named or names[:2]  # a shot that names nobody else still has the cast of the bible in the room


_FINGER_COUNT_RE = re.compile(r"\b(?:hold|holds|holding|raise|raises|raising|show|shows|showing|count|counts|"
                              r"counting|lift|lifts|lifting|up)\b[^.;]{0,40}?\bfingers\b|\bon (?:their|his|her) "
                              r"fingers\b", re.I)


def counting_clip_prompt(options: dict, visual_prompt: str, *, placings, sung_numbers, from_hug: bool = False,
                         correction: str = "", seconds: float = 10) -> str | None:
    """A short prompt for a song-timed counting shot that starts on the previous
    clip's last frame: what the first frame shows, each placing on its sung
    number, then an ending that keeps the placer's hands busy far from the table.
    Seen live (muse, project 19, 2026-11-29): the stacked rule prompt (8.5k chars)
    ended one ball over in 14 of 14 takes; this form ended right in 5 of 6, the
    hug being what stopped the extra placing. ``None`` when the shot is no such step."""
    counts = row_counts(visual_prompt)
    if not counts or counts[1] == counts[0]:
        return None
    first, final, noun = counts
    steps = final - first
    if len(placings) != steps or len(sung_numbers) != steps:
        return None
    one = _singular(noun)
    who = _placer(visual_prompt)
    if who == "the one who places them":
        return None
    others = _others(options, visual_prompt, who)
    checks = end_checks(visual_prompt) or {}
    end_held = checks.get("held") or {}
    box = next(iter(end_held), None) or next(iter(checks.get("visible") or ()), None)
    source = f"the {box}" if box else "its place"
    # what the container holds before the first placing, said only when the shot explicitly promises
    # visible counts inside the container and its numbers add up; deep opaque containers hide their
    # contents below the rim so only the table count is tracked.
    in_box = ((start_checks(visual_prompt) or {}).get("held") or {}).get(box) if box and box in end_held else None
    if in_box is not None and in_box - end_held.get(box, -1) != steps:
        in_box = None
    look = _look_of(visual_prompt, noun)
    things = f"{(look + ' ') if look else ''}{noun}"

    # the children show the table's count on their fingers when the storyboard has them do it; the
    # compact prompt keeps nothing else of the shot's ACTION ("a finger's width away" is no counting)
    fingers = bool(others and _FINGER_COUNT_RE.search(visual_prompt or ""))

    def left(n: int) -> str:
        return f"the {box} now empty" if n == 0 else f"{_count_word(n)} left in the {box}"

    action = _ACTION_RE.search(visual_prompt or "")
    spots = [m.group(1).strip() for m in _SPOT_RE.finditer(action.group(1))] if action else []
    style = (options.get("bible_style") or "").strip().rstrip(".")
    lines = [f"{style}. " if style else ""]
    lines[0] += (f"One continuous {_seconds_text(float(seconds))}-second static locked-off shot, framing "
                 "exactly as in the supplied image, which is the first frame. The people, their clothes, the room and "
                 "every object look exactly as in that image.")
    box_at = _box_spot(visual_prompt, box)[0] if box else ""
    if in_box:
        where = (f"; exactly {COUNT_WORDS_CAP.get(in_box, in_box)} {things} lie side by side in the {box}"
                 f"{(' ' + box_at) if box_at else ''}, each one visible")
    elif box:
        where = f"; the {box} holds the other {noun}"
    else:
        where = ""
    if from_hug and others:
        state = ""
        pose = (f"{who} kneels behind the table between {' and '.join(others)}, one arm around each"
                if len(others) > 1 else f"{who} kneels behind the table beside {others[0]}, an arm around "
                f"{others[0]}'s shoulders")
        lines.append(f"The first frame shows exactly {COUNT_WORDS_CAP.get(first, first)} {things} in a row on the "
                     f"table{where}. {pose}.")
    else:
        start = _SHOT_RE.search(visual_prompt or "")
        state = start.group(0).replace("START:", "", 1).strip() if start else ""
        lines.append(f"The first frame shows: {state}")
    timing = " and ".join(f'"{w}" at second {_seconds_text(t)}' for w, t in zip(sung_numbers, placings))
    act = [f"The song sings {timing}."]
    from_kneel = bool(not from_hug and re.search(r"\bkneels?\b", state, re.I))
    wrongs = _WENT_WRONG_RE.findall(correction or "")
    too_few = bool(wrongs and any(int(a) < int(b) for a, b in re.findall(r"(\d+) (?!in )[^;]*?instead of (\d+)", wrongs[-1])))
    if from_hug and others:
        act.append(f"In the first second {who} lets go, stands up and steps back to the place next to {source}.")
    elif from_kneel:
        act.append(f"In the first second {who} stands up and steps to the right side of the table next to {source}.")
    for i, (word, spot) in enumerate(zip(sung_numbers, spots + [""] * steps)):
        row = first + i + 1
        lead = f"{who} takes ONE {one}" if i == 0 else f"then takes ONE more {one}"
        if i:
            act.append(f"{who} smiles at the children, hands lowered,")
        tally = f"{_count_word(row)} on the table" + (f", {left(in_box - i - 1)}" if in_box else "")
        act.append(f"{lead} from {source} and sets it on the table {spot or 'next to the others'} as \"{word}\" is "
                   f"sung ({tally}).")
        if fingers:
            act.append(f"{' and '.join(others)} count along, {'each ' if len(others) > 1 else ''}holding up "
                       f"{_count_word(row)} {'finger' if row == 1 else 'fingers'}.")
    last = _ORDINALS[final - 1] if 0 < final <= len(_ORDINALS) else f"{final}th"
    # Keep the placer's hands clearly away from the table after the last placing WITHOUT kneeling or
    # hugging mid-count (seen live, project 22: hugging every 7 s caused awkward stand-kneel loops
    # and distracted Flow from placing the balls).
    overhead = bool(re.search(r"\b(?:high-angle|top-down|overhead|bird'?s-eye|first-person|POV|hands only)\b",
                              visual_prompt or "", re.I))
    if overhead:
        act.append(f"Right after the {last} {one} is set down, {who}'s hands withdraw cleanly from the table and stay "
                   f"out of the way until the last frame, away from the table and {source}.")
    elif others:
        act.append(f"Right after the {last} {one} is set down, {who} takes a half step back from the table, clasps "
                   f"both hands together at waist height, and smiles warmly toward the children until the last frame, "
                   f"hands away from the table and {source}.")
    else:
        act.append(f"Right after the {last} {one} is set down, {who} steps away from the table, folds both arms and "
                   f"sways to the beat until the last frame, hands away from the table and {source}.")
    rest = in_box - steps if in_box else None
    kept = ("" if rest is None else f" and the {box} empty" if rest == 0
            else f" and exactly {COUNT_WORDS_CAP.get(rest, rest)} in the {box}")
    act.append(f"The clip ends with exactly {COUNT_WORDS_CAP.get(final, final)} {things} on the table{kept}.")
    lines.append(" ".join(act))
    if in_box:
        lines.append(f"Each {one} on the table is one {who} lifts out of the {box}, one at a time with only one "
                     f"{one} in hand, so the {box} visibly holds one {one} fewer after every placing; nothing is put "
                     f"back into it. The {box} stays {box_at or 'where it is in the first frame'}, fully in view, "
                     "from the first to the last frame.")
    elif box:
        lines.append(f"The {box} is deep and opaque so the {noun} inside stay hidden below its rim; {who} reaches into "
                     f"the {box} and lifts ONE {one} out at a time with only one {one} in hand. The {box} stays "
                     f"{box_at or 'where it is in the first frame'}, fully in view, from the first to the last frame.")
    # the newest note is the last one: the scene's stored correction (an older render) comes first, then
    # what the last take of this job got wrong. Seen live (project 19): eight retakes in a row were told
    # the stale note of a render before, never what their own last take did.
    if wrongs:
        lines.append(f"A previous take went wrong ({wrongs[-1]}). This take places exactly {_count_word(steps)} "
                     f"{noun if steps != 1 else one}, one at a time, and no more.")
    lines.append(f"No {one} rolls, appears or disappears. Real-time speed. No text or captions. Static locked-off "
                 "framing from the first to the last frame: the camera never moves, zooms or cuts closer, and the "
                 "whole table stays in the frame.")
    if ZOOM_FINDING in (correction or "") or "the camera zoomed in" in (correction or ""):
        lines.append("The previous take zoomed in during the ending: this take stays in the wide shot of the first "
                     "frame until the last frame, the people as small as they are in the first frame.")
    return "\n\n".join(lines)


def sung_numbers(lyrics: str, start: float, end: float) -> list[str]:
    """The number word sung at each counting step inside ``start``-``end``."""
    out = []
    for t, _ in step_lines(lyrics):
        if start - 0.25 <= t < end - 0.25:
            text = next((x for s, x in _timed_lines(lyrics) if abs(s - t) < 0.01 and x), "")
            words = _SUNG_NUMBER_RE.findall(text)
            out.append(words[0].capitalize() if words else text)
    return out


def rest_rule(visual_prompt: str, placings=(), seconds: float | None = None) -> str:
    """What the hands do after the last placing of a counting shot, with the
    seconds it lasts. Seen live (muse, project 19): a 10 s clip with two placings
    done by second 5 kept taking balls from the basket until it had placed four:
    "the hands never go back" left the hands with nothing else to do."""
    counts = row_counts(visual_prompt)
    if not counts or counts[1] == counts[0]:
        return ""
    final, noun = counts[1], counts[2]
    who = _placer(visual_prompt)
    box = next(iter((end_checks(visual_prompt) or {}).get("held") or {}), None)
    away = f", away from the {box}" if box else ""
    steps = counts[1] - counts[0]
    rest = (f"{who} steps half a step back from the table{away}, keeps both hands up at chest height and claps "
            f"softly or sways to the beat; nobody reaches toward the {box or 'place the ' + noun + ' come from'} or "
            f"the {noun} again, and exactly {_count_word(final)} {noun} stay in the row.")
    one = _singular(noun)
    last = _ORDINALS[final - 1] if 0 < final <= len(_ORDINALS) else f"{final}th"
    # seen live (muse, project 19): told to rest "from second 6.5", the teacher set the fourth ball down by
    # second 3.5, filled the gap with a fifth and only then rested; the rest starts at the last placing itself
    now = (f"There {'is' if steps == 1 else 'are'} exactly {_count_word(steps)} placing{'s' if steps != 1 else ''} "
           f"in this clip. The moment the {last} {one} is set down")
    if placings and seconds:
        done = round(min(float(seconds), float(placings[-1]) + 1.0), 1)
        if float(seconds) - done < 1.0:
            return ""
        now += f" (due by second {_seconds_text(done)}, or earlier if the placings run early)"
    return (f"{now}, the placing is over: from that moment to the last frame {rest} No further {one} is taken, "
            f"however much of the clip is left.")


def clip_prompt_parts(options: dict, visual_prompt: str, sung: str = "", seeded: bool = False,
                      previous: str = "", correction: str = "", ends_on_image: bool = False,
                      location: str = "", placings=(), seconds: float | None = None) -> list[tuple[str, int]]:
    """The pieces of :func:`clip_prompt` with their drop rank (0 = always kept)."""
    style = (options.get("bible_style") or "").strip().rstrip(".")
    shot = drop_place_names(options, drop_future_objects((visual_prompt or "").strip()))
    cast = cast_entries(options.get("bible_character") or "")
    character = cast_for_shot(options.get("bible_character") or "", shot).strip().rstrip(".")
    world = (options.get("bible_world") or "").strip().rstrip(".")
    place = location_look(options, location)
    if not (style or character or world):
        return [(text, 0) for text in (shot, sung.strip()) if text]
    parts = []
    if style:
        parts.append((f"{style}.", 0))
    if character:
        label = "Characters, identical in every shot" if cast else "Main character, identical in every shot"
        parts.append((f"{label}: {character}.", 0))
        if cast:
            # Non-droppable identity lock: prevents face/height/accessory drift or cloned kids across cuts.
            parts.append(("Keep exact character count, faces, hairstyles, accessories, relative heights and outfits "
                          "identical in every frame; never morph, swap or duplicate anyone.", 0))
    if world:
        parts.append((f"Setting: {world}.", 0))
    if place:
        parts.append((f"Place, the same every time it appears: {place[1].rstrip('.')}.", 0))
    parts.append((f"Shot: {shot}", 0))
    tally = count_rule(shot)
    if tally:
        parts.append((tally, _DROP_SONG_PLACING))
    timeline = placing_timeline(shot, placings, seconds)
    if timeline:  # dropped last, and only for a short prompt limit (seedance 2.0: 4000)
        parts.append((timeline, _DROP_SONG_PLACING))
    after = rest_rule(shot, placings, seconds)
    if after:
        parts.append((after, _DROP_SONG_PLACING))
    if correction:
        parts.append((correction, 0))
    if seeded:
        if previous and "START:" not in shot:
            end = _END_RE.search(previous)
            parts.append((f"It continues directly from the previous shot, which showed: "
                          f"{(end.group(1) if end else previous).strip()}", _DROP_PREVIOUS))
        parts.append((SEEDED_SHOT, 0))
    if ends_on_image:
        parts.append((ENDING_SHOT, 0))
    counts = row_counts(shot)
    if counts and counts[1] - counts[0] > 1:
        parts.append((ONE_AT_A_TIME, 0))
    if sung:
        parts.append((sung, 0))
        action = _ACTION_RE.search(shot)
        if action and re.search(r"\b(?:places?|puts?|sets?)\b", action.group(1), re.I):
            parts.append((SONG_REACH, 0))
            parts.append((SONG_PLACING, _DROP_SONG_PLACING))
    if _STILL_CAMERA_RE.search(shot.split("START:")[0]):
        parts.append((CAMERA_LOCK, _DROP_CAMERA))
    parts.append((SHOT_STABLE + _style_lock(options), 0))
    parts.append((REAL_TIME, 0))
    parts.append((SHOT_CRAFT if counts_objects(options.get("genre")) else SHOT_CRAFT_STORY, _DROP_CRAFT))
    parts.append((NO_TEXT, 0))
    return parts


def _joined(parts: list[tuple[str, int]]) -> str:
    return " ".join(text for text, _ in parts)


def prompt_sizes(parts: list[tuple[str, int]]) -> tuple[int, int]:
    """(full length, length with every optional piece dropped)."""
    return len(_joined(parts)), len(_joined([p for p in parts if not p[1]]))


def fit_prompt(parts: list[tuple[str, int]], limit: int | None) -> str:
    """Join the pieces, dropping optional ones (highest rank first) until it fits
    ``limit``; a prompt still too long is cut at a word as a last resort."""
    for rank in sorted({r for _, r in parts if r}, reverse=True):
        if not limit or len(_joined(parts)) <= limit:
            break
        parts = [p for p in parts if p[1] != rank]
    text = _joined(parts)
    if limit and len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0]
    return text


def clip_prompt(options: dict, visual_prompt: str, sung: str = "", seeded: bool = False, previous: str = "",
                limit: int | None = None, location: str = "") -> str:
    """Final prompt for one clip: fixed bible + the shot (+ in song mode what is
    sung during it, + for a seeded clip the order to continue its image and,
    when the shot does not spell out its START, what the previous shot showed).
    Projects planned before the bible existed have empty bible fields and keep
    their prompt. ``limit`` (see :func:`prompt_limit`) keeps it within what the
    video model accepts."""
    return fit_prompt(clip_prompt_parts(options, visual_prompt, sung, seeded, previous, location=location), limit)


_BPM_RE = re.compile(r"(\d{2,3})\s*BPM", re.I)


def _seconds_text(t: float) -> str:
    return f"{max(t, 0.0):.1f}".rstrip("0").rstrip(".")


def sung_direction(options: dict, start: float, end: float) -> str:
    """Song mode: lyric lines heard between ``start`` and ``end`` (timeline
    seconds), timed from the clip's own start, plus the tempo — the video model
    otherwise invents a generic dance that ignores the words and the beat."""
    heard = [(s, text) for s, e, text in parse_lyrics(options.get("lyrics") or "", end) if e > start + 0.25]
    # Lines starting in this shot; a line carried over from the previous shot
    # only when nothing new starts here (it was mostly sung back there).
    lines = [(s - start, text) for s, text in heard if s >= start - 0.25] or [(0.0, t) for _, t in heard[-1:]]
    bpm = _BPM_RE.search(options.get("music_prompt") or "")
    tempo = f" at {bpm.group(1)} BPM" if bpm else ""
    if not lines:
        return f"Music plays (instrumental); the character moves on the beat{tempo}." if tempo else ""
    # one decimal: "4s" for a number sung at 4.5 s put the placing half a second early
    timed = "; ".join(f'{_seconds_text(t)}s "{text}"' for t, text in lines)
    return (f"A song is sung during this shot ({timed}): the character sings along with simple, happy body movement "
            f"on the beat{tempo}, without hand signs, finger counting or waving.")


def has_bible(options: dict) -> bool:
    return any((options.get(f"bible_{key}") or "").strip() for key in BIBLE_KEYS)


class PlanError(ValueError):
    pass


def extract_json(text: str) -> dict:
    """Parse the first JSON object in an LLM reply (tolerates code fences/prose
    and trailing commas — a common LLM slip in long replies)."""
    cleaned = re.sub(r"```(?:json)?", "", text or "").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise PlanError("model tidak mengembalikan JSON storyboard")
    body = cleaned[start:end + 1]
    try:
        data = json.loads(body)
    except ValueError:
        try:
            data = json.loads(re.sub(r",\s*([}\]])", r"\1", body))
        except ValueError as exc:
            raise PlanError("JSON storyboard tidak valid") from exc
    if not isinstance(data, dict):
        raise PlanError("JSON storyboard tidak valid")
    return data


def min_clip_seconds(clip_seconds: int) -> int:
    """Shortest clip to plan / request. Video models commonly reject < 4 s
    (seen live: "supported range: 4-30 seconds")."""
    return min(MIN_CLIP_SECONDS, clip_seconds)


# Clip lengths each video model accepts, (min, max) seconds: Dreamina's duration
# picker (``get_common_config``, checked 2026-11-12: Seedance 2.0 / Fast / Mini
# 4-15 s, Seedance 2.5 4-30 s). Unknown models: the profile's number as is.
# muse-web-video: every clip came back 10.0 s whatever duration was asked (project 19, 2026-11-27:
# 9, 6, 6, 9 and 10 s asked), so it is planned and requested as a fixed 10 s.
# flow-* (Google Flow Omni / Veo): every clip returned 8.0 s whatever duration was asked
# (project 22, 2026-12-07: 4, 6, 7 and 10 s asked), so plan and request it as a fixed 8 s.
CLIP_RANGES = (("seedance-2.5", (4, 30)), ("seedance-2.0", (4, 15)), ("muse-web-video", (10, 10)), ("flow-", (8, 8)))


def clip_range(video_model: str) -> tuple[int, int] | None:
    name = (video_model or "").lower()
    return next((span for key, span in CLIP_RANGES if key in name), None)


def fixed_clip(video_model: str) -> bool:
    """Whether the video model makes clips of one length only."""
    span = clip_range(video_model)
    return bool(span and span[0] == span[1])


def clip_limit(video_model: str, clip_seconds) -> int:
    """Longest clip to plan and request: the profile's setting, kept inside what
    the video model accepts."""
    try:
        seconds = int(clip_seconds or 5)
    except (TypeError, ValueError):
        seconds = 5
    span = clip_range(video_model)
    return max(span[0], min(span[1], seconds)) if span else seconds


# Several counting steps in one clip: fewer cuts between shots that belong
# together (every cut is a chance for a jump, seen live in a 0-5 count cut into
# five clips). Only for clips long enough to give each placing its own ~3 s.
MANY_STEPS_FROM = 8  # seconds of clip
MAX_COUNT_STEPS = 3


def count_steps(clip_seconds: int) -> int:
    """Most counting steps (objects placed one by one) one clip may hold."""
    return MAX_COUNT_STEPS if clip_seconds >= MANY_STEPS_FROM else 1


_EXTRA_SECTION_RE = re.compile(r"\b(CAMERA|LIGHTING|LIGHT|LENS):\s*(.*?)(?:\.(?=\s|$)|(?=\s*\b(?:START|ACTION|END|CAMERA|"
                               r"LIGHTING|LIGHT|LENS):)|$)", re.S)


def tidy_sections(prompt: str) -> str:
    """Some chat models add "CAMERA: ... LIGHTING: ..." sections after START or END
    (seen locally with muse-web). Inside START/END they are copied into every
    continuing shot and hide the camera rule; they belong in the head, once."""
    text = (prompt or "").strip()
    if "START:" not in text or not _EXTRA_SECTION_RE.search(text.split("START:", 1)[1]):
        return text
    head, rest = text.split("START:", 1)
    extras: list[str] = []
    for m in _EXTRA_SECTION_RE.finditer(rest):
        piece = m.group(2).strip().rstrip(".")
        if piece and piece not in extras:
            extras.append(piece)
    rest = _EXTRA_SECTION_RE.sub("", rest)
    rest = re.sub(r"\s{2,}", " ", rest).strip()
    head = ". ".join(x for x in [head.strip().rstrip("."), *extras] if x).strip()
    return (f"{head}. " if head else "") + "START: " + rest


def overfull_scenes(scenes: list[dict], clip_seconds: int) -> list[int]:
    """Indexes of shots whose row grows by more counted objects than one clip may
    place (:func:`count_steps`)."""
    most, out = count_steps(clip_seconds), []
    for i, scene in enumerate(scenes):
        end, start = end_checks(scene["visual_prompt"]), start_checks(scene["visual_prompt"])
        if not (end and end.get("count")):
            continue
        first = start["count"] if start and start.get("count") and start.get("noun") == end["noun"] else 0
        if end["count"] - first > most:
            out.append(i)
    return out


def counts_objects(genre_id: str | None) -> bool:
    """Whether a genre's shots get the counted-object rules and checks (kids,
    explainers, and ``auto`` / older projects that may count)."""
    picked = genres.get(genre_id)
    return picked is None or picked.teaching


def normalize(data: dict, *, clip_seconds: int, limit_seconds: int, genre: str = "", fixed: bool = False) -> dict:
    """Clamp durations, drop empty scenes, and stop before the preset limit."""
    min_s = clip_seconds if fixed else min_clip_seconds(clip_seconds)
    scenes, total = [], 0.0
    for raw in data.get("scenes") or []:
        if not isinstance(raw, dict):
            continue
        visual = str(raw.get("visual_prompt") or "").strip()
        if not visual:
            continue
        try:
            seconds = float(raw.get("duration") or clip_seconds)
        except (TypeError, ValueError):
            seconds = float(clip_seconds)
        seconds = float(max(min_s, min(clip_seconds, round(seconds))))
        if total + seconds > limit_seconds:
            break
        visual = tidy_sections(visual)
        scenes.append({"visual_prompt": visual, "narration": str(raw.get("narration") or "").strip(),
                       "duration": seconds, "continues": bool(scenes) and raw.get("continues") is True,
                       "location": str(raw.get("location") or "").strip()[:LOCATION_NAME_MAX]})
        total += seconds
    if not scenes:
        raise PlanError("storyboard kosong")
    if counts_objects(str(data.get("genre") or "").strip().lower() or genre):
        chain_counting_shots(scenes)
        keep_sources(scenes)  # a story's "lifts her eyes from the letter" is no object source
    link_shots(scenes)
    raw_bible = data.get("bible") if isinstance(data.get("bible"), dict) else {}
    bible = {key: str(raw_bible.get(key) or "").strip()[:CHARACTER_MAX if key == "character" else 1200]
             for key in BIBLE_KEYS if key != "locations"}
    bible["locations"] = locations_text(raw_bible.get("locations"))
    raw_concept = data.get("concept") if isinstance(data.get("concept"), dict) else {}
    beats = raw_concept.get("beats") if isinstance(raw_concept.get("beats"), list) else []
    concept = {"promise": str(raw_concept.get("promise") or "").strip()[:300],
               "beats": [str(b).strip()[:200] for b in beats if str(b).strip()][:30]}
    genre = str(data.get("genre") or "").strip().lower()
    return {"title": str(data.get("title") or "").strip()[:120], "scenes": scenes, "bible": bible,
            "concept": concept if concept["promise"] else {},
            "music_prompt": str(data.get("music_prompt") or "").strip()[:2000],
            "genre": genre if genres.get(genre) else "",
            "series": series_outline(data.get("series"))}


_SONG_MODE = ("This project is a music video with a sung song: write every narration as sung lyrics, and make the "
              "music_prompt a song (vocals) rather than instrumental background music.")

_ONE_STEP = ("ONE counting step per shot: ACTION moves exactly one counted object, so counting from 0 to 5 takes five "
             "shots (plus an opening and a closing shot when the idea needs them); never two placings in one shot, "
             "because the video model loses or doubles objects when one clip holds several. Without a song the placing "
             "is done by the third second of the clip; in a song the placing falls on the lyric line of the number it "
             "brings the count to.")
_MANY_STEPS = ("At most {steps} counting steps per shot, done one after another: ACTION moves the counted objects ONE AT A "
               "TIME, each with its own complete movement (take one from the place, set it down, hands back) before the "
               "next one starts, never two at once, so counting from 0 to 5 takes two shots (e.g. 0 to 2, then 2 to 5) "
               "plus an opening and a closing shot when the idea needs them. Every placing is a separate sentence of "
               "ACTION saying the hand takes one object from the place and naming its spot (\"takes one apple from the "
               "basket, places it directly to the left of the first\"), the row growing away from the basket. Without a song spread the placings evenly, about one every three seconds, the "
               "first by the second second; in a song each placing falls on the lyric line of the number it brings the "
               "count to.")


def _counting_rule(clip_seconds: int) -> str:
    steps = count_steps(clip_seconds)
    return _ONE_STEP if steps == 1 else _MANY_STEPS.format(steps=steps)


def _series_block(genre_id: str, episode: dict | None) -> tuple[str, str]:
    """(rules, JSON format piece) for a series episode; empty for a single video.

    ``episode``: ``{"number": n, "of": total (0 = the planner decides), "outline":
    the season written with episode 1}``."""
    if not episode or not (genres.series_capable(genre_id) or genres.get(genre_id) is None):
        return "", ""
    number, total = int(episode.get("number") or 1), int(episode.get("of") or 0)
    outline = episode.get("outline") or {}
    if number <= 1 and not outline.get("episodes"):
        if total == 1:
            return "", ""
        count = (f"of exactly {total} episodes" if total > 1
                 else "— choose how many episodes the story needs, between 3 and 12")
        rules = (f"SERIES: this video is EPISODE 1 of a series {count}. First write the whole season in \"series\": a "
                 "logline and one entry per episode with \"title\" (in the narration language), \"phase\", "
                 "\"summary\" (English, 2-3 sentences: what happens) and \"cliffhanger\" (English: the last image or "
                 f"question). The season moves through these phases in order, each with at least one episode: "
                 f"{genres.SEASON_PHASE_TEXT}; \"phase\" is one of {', '.join(genres.SEASON_PHASES)}. "
                 f"{genres.EPISODE_SHAPE} Then plan the scenes of episode 1 ONLY, following its summary and ending on "
                 "its cliffhanger. The bible covers the whole season: every recurring character and every location the "
                 "season will use. The title is the series title plus \"Episode 1\" in the narration language.")
        piece = ('"series": {"logline": "...", "episodes": [{"title": "...", "phase": "opening", "summary": "...", '
                 '"cliffhanger": "..."}]}, ')
        return rules, piece
    episodes = outline.get("episodes") or []
    total = total or len(episodes)
    lines = []
    for i, item in enumerate(episodes, start=1):
        mark = "DONE" if i < number else "THIS EPISODE" if i == number else "later"
        lines.append(f"{i}. [{mark}] ({item.get('phase') or '-'}) {item.get('title') or ''}: {item.get('summary') or ''}"
                     + (f" Cliffhanger: {item['cliffhanger']}" if item.get("cliffhanger") else ""))
    final = number >= total
    rules = (f"SERIES: this video is EPISODE {number} of {total}. Logline: {outline.get('logline') or '-'}\n"
             "Season outline:\n" + "\n".join(lines) + "\n"
             f"{genres.EPISODE_SHAPE} Plan only THIS EPISODE, following its summary"
             + (" and resolving the story." if final else " and ending on its cliffhanger.")
             + " Open with a hook that picks up where the previous episode's cliffhanger left the viewer. The bible "
             "in the request is FIXED: copy character, world, style and every location word for word into \"bible\"; "
             "add a location only when this episode needs a place the season has not used yet. The title is the series "
             f"title plus \"Episode {number}\" in the narration language.")
    return rules, ""


def _rules(language: str, clip_seconds: int, target: int, limit: int, aspect: str, song: bool = False,
           genre: str = genres.DEFAULT, episode: dict | None = None, fixed: bool = False) -> dict:
    picked = genres.get(genre)
    teaching = picked is None or picked.teaching
    series, series_json = _series_block(genre, episode)
    if picked is None:
        craft = _STORY_CRAFT.format(when="When the genre you pick is a told story (not kids or explainer): ")
    else:
        craft = "" if teaching else _STORY_CRAFT.format(when="")
    return {
        "craft": craft,
        "counting": _counting_rule(clip_seconds),
        "song": _SONG_MODE if song else "",
        "genre": genres.block(genre),
        "series": series, "series_json": series_json,
        "teaching": _TEACHING if teaching else "",
        "objects": _OBJECTS.format(counting=_counting_rule(clip_seconds)) if teaching else "",
        "language": language, "min_s": clip_seconds if fixed else min_clip_seconds(clip_seconds), "max_s": clip_seconds,
        "words": int(clip_seconds * WORDS_PER_SECOND), "wps": WORDS_PER_SECOND,
        "target": target, "limit": limit, "aspect": aspect,
    }


_REPAIR = ("Convert your previous answer into the required JSON only — no prose, no markdown. "
           'Format: {"title": "...", "genre": "...", "bible": {"character": "...", "world": "...", '
           '"locations": [{"name": "...", "look": "..."}], "style": "..."}, '
           '"scenes": [{"location": "...", "visual_prompt": "...", "continues": false, "narration": "...", "duration": 5}]}')


def _ask_json(client, model: str, instructions: str, request: str, temperature: float) -> dict:
    """Ask for storyboard JSON with the rules inside the *user* message.

    Some gateways drop or replace client system prompts (the CodeBuddy
    transport does), so rules in ``system`` never reach the model. One repair
    turn converts a prose reply into JSON before giving up.
    """
    messages = [{"role": "user", "content": instructions + "\n\n---\n\n" + request}]
    reply = client.chat(model, messages, temperature=temperature, max_tokens=PLAN_MAX_TOKENS)
    try:
        return extract_json(reply)
    except PlanError:
        messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": _REPAIR}]
        return extract_json(client.chat(model, messages, temperature=0.2, max_tokens=PLAN_MAX_TOKENS))


# A season outline plus a dozen detailed shots runs past 4k tokens (seen locally: a
# 12k-character reply ended mid JSON and the storyboard was rejected).
PLAN_MAX_TOKENS = 16000


_REFERENCE = """

Reference video (a breakdown of a video the user wants to recreate): take its hook, structure, pacing, camera
language, light and look, and fit them to the idea above and to the rules. The idea wins where they differ. Never
copy brands, logos, real people's identities or on-screen text from it.
{reference}"""


_FROM_SONG = """

The song already exists, so the picture follows it. Write exactly {count} scenes, one for each part below and in this
order. Each visual_prompt shows what is sung in that part, at the moment it is sung, keeping its numbers, names and
objects exact; a part with no words shows a matching instrumental moment. Copy each part's words into "narration".
{parts}"""


def plan_storyboard(client, model: str, *, prompt: str, language: str, clip_seconds: int, target_seconds: int,
                    limit_seconds: int, aspect: str, song: bool = False, lyrics: str = "",
                    song_seconds: float | None = None, genre: str = genres.DEFAULT,
                    episode: dict | None = None, bible: dict | None = None, fixed_clip: bool = False,
                    reference: str = "") -> dict:
    """Scenes for an idea. With timed lyrics they follow the song: its lines decide
    how many scenes there are, what each says and how long it lasts. ``genre``
    picks the story structure and direction; ``episode`` plans one episode of a
    series (see :func:`_series_block`), with the series' fixed ``bible``.
    ``reference`` is the breakdown of a reference video (:mod:`inspire`) whose
    craft the storyboard recreates."""
    total = song_seconds or target_seconds
    parts = lyric_parts(lyrics, total, clip_seconds, fixed=fixed_clip) if lyrics else []
    request = "Video idea: " + prompt
    if reference.strip():
        request += _REFERENCE.format(reference=reference.strip()[:6000])
    if bible and any(bible.values()):
        request += "\n\nFixed bible:\n" + json.dumps(bible, ensure_ascii=False)
    if parts:
        listed = "\n".join(f"{i + 1}. {_clock(start)}-{_clock(end)}: {words or '(instrumental)'}"
                           for i, (start, end, words) in enumerate(parts))
        request += _FROM_SONG.format(count=len(parts), parts=listed)
    rules = _rules(language, clip_seconds, min(total, limit_seconds), limit_seconds, aspect, song, genre, episode,
                   fixed=fixed_clip)
    data = _ask_json(client, model, _SYSTEM.format(**rules), request, temperature=0.7)
    board = normalize(data, clip_seconds=clip_seconds, limit_seconds=limit_seconds, genre=genre, fixed=fixed_clip)
    crowded = overfull_scenes(board["scenes"], clip_seconds) if not parts and counts_objects(board["genre"] or genre) else []
    if crowded:
        # seen locally: five placings in one 9 s clip came out with balls doubled and lost
        most = count_steps(clip_seconds)
        fix = (f"Scenes {', '.join(str(i + 1) for i in crowded)} place more than {most} counted object"
               f"{'s' if most > 1 else ''} in one shot. Split each of them into continuing shots of at most {most} "
               "placing(s), keep every other scene and the bible as they are, and return the COMPLETE storyboard JSON.")
        try:
            fixed = normalize(_ask_json(client, model, _SYSTEM.format(**rules),
                                        request + "\n\nYour storyboard:\n" + json.dumps(data, ensure_ascii=False)
                                        + "\n\n" + fix, temperature=0.4),
                              clip_seconds=clip_seconds, limit_seconds=limit_seconds, genre=genre, fixed=fixed_clip)
            if len(overfull_scenes(fixed["scenes"], clip_seconds)) < len(crowded):
                board = {**fixed, "series": fixed["series"] or board["series"]}
        except PlanError:
            pass
    if len(board["scenes"]) == len(parts):
        for scene, (start, end, words) in zip(board["scenes"], parts):
            scene["duration"], scene["narration"] = round(end - start, 3), words
    return board


def edit_storyboard(client, model: str, *, storyboard: dict, instruction: str, language: str,
                    clip_seconds: int, limit_seconds: int, aspect: str, song: bool = False,
                    genre: str = genres.DEFAULT, fixed_clip: bool = False) -> dict:
    rules = _rules(language, clip_seconds, limit_seconds, limit_seconds, aspect, song, genre, fixed=fixed_clip)
    instructions = _SYSTEM.format(**rules) + "\n\n" + _EDIT.format(**rules)
    request = ("Current storyboard:\n" + json.dumps(storyboard, ensure_ascii=False)
               + "\n\nInstruction: " + instruction)
    data = _ask_json(client, model, instructions, request, temperature=0.4)
    return normalize(data, clip_seconds=clip_seconds, limit_seconds=limit_seconds, genre=genre, fixed=fixed_clip)


_PROMPT_REVIEW_SYSTEM = """You are a senior AI video production director reviewing a user's video prompt BEFORE storyboard planning begins.
Your job is to catch real pitfalls that cause AI video models to glitch, hallucinate, lose continuity, or waste retakes — NOT to nitpick grammar or rewrite a good prompt unnecessarily.

Check for these concrete AI-video pitfalls:
1. Finger counting or exact hand signs ("menghitung dengan jari", "angkat 3 jari", "point to the third item") — video models almost always produce wrong finger counts or waving hands. Suggest nodding, singing, or looking at each object instead.
2. Contradictory or stacked numbers / visible counts inside a basket (e.g. "total 10, more than 10 inside, only 5 visible on surface, then reach inside") — visible piles inside containers flicker and glitch between clips. Suggest a deep, solid, opaque woven basket whose remaining contents stay hidden below the rim, so only the objects placed on the table are counted.
3. Crowded front-view tabletop when counting 6+ objects (e.g. 1 to 10 in one flat front row) — objects overlap and run out of table width. Suggest a clean 3-part camera flow: wide opening shot with the characters, then switching to a locked-off elevated high-angle shot looking down across the broad tabletop (arranging objects cleanly in two tidy rows of 5) while counting, and cutting back to a wide celebration shot at the end.
4. Conditional or multi-branch logic in short clips ("if the students make a mistake, the teacher looks at them") — video models cannot execute if/else conditions in 4-10s clips. Suggest a concrete, single visual action ("focuses on placing objects while occasionally smiling warmly at the students").
5. Unspecified or multicoloured counted objects ("bola warna-warni" while counting exact numbers) — causes objects to morph colours between clips. Suggest one clear uniform colour and size.
6. On-screen text, readable numbers, labels, posters, or logos — AI video models render garbled text.
7. Mentioning physical camera gear like "tripod" or "DSLR camera" inside the scene — models often draw a physical camera on a tripod inside the room.
8. Overcrowded OR under-filled scope for the target duration:
   - Too many items crammed into a short clip (<45s), OR
   - Too few items stretched across a long video (>= 90s, e.g. only 3-4 letters/objects like A-D in a 180s / 3-minute video causes 100+ seconds of repetitive filler!). For a 2-3 minute educational video, suggest expanding to 8-10 items (e.g. A-H or A-J split into 2 clean rounds of 4-5 objects where the table resets between rounds) or shortening duration to ~60s.
9. Too many characters in one frame (5+ people, e.g. 1 teacher + 4+ students) — AI video models frequently clone, merge, or swap faces on small background kids across cuts. Recommend 1 teacher + 2-3 clearly distinct students with fixed screen-left-to-screen-right seating and distinct shirt colours.
10. Ambiguous spatial placement ("di sebelah kiri" without clarifying viewer/screen side) or typos that alter meaning. Suggest explicit viewer-relative order ("berjajar rapi dari kanan ke kiri layar, benda yang sudah ditaruh tetap diam di tempatnya").
11. Empty praise instead of a look ("epic", "stunning", "4K", "ultra realistic", "sinematik banget") with no medium, light, palette or lens feel — video models fall back to generic game-CG. Suggest concrete look words (e.g. "live action, 35mm lens feel, soft window light from the left, muted teal-and-warm grade, light film grain").
12. Feelings or events with no visible behaviour or physical cause ("dia sedih", "suasana jadi tegang", "tiba-tiba meledak" with nothing that causes or shows it) — the model cannot film an abstract state. Suggest what the camera sees (a held breath, hands that stop, wind pushing the curtain, dust falling after the impact).

Rules:
- Reply in the SAME language as the user's prompt (Indonesian if the prompt is Indonesian; English if English).
- If the prompt is already clear, concrete, and free of these pitfalls, return "ok": true, "issues": [], and keep "improved_prompt" equal to the user's prompt.
- If there ARE real pitfalls, return "ok": false, list at most 4 concise, high-impact issues, and write a clean, ready-to-use "improved_prompt" that keeps the user's exact title, characters, style, core topic, and counting range while fixing every flagged issue.
- Reply with JSON only, no markdown fences, no extra prose:
{"ok": false, "summary": "1 concise sentence", "issues": [{"title": "Short issue title", "detail": "Why it causes glitches and how the fix solves it"}], "improved_prompt": "Full improved prompt ready to use"}"""


def review_prompt(client, model: str, *, prompt: str, genre: str = genres.DEFAULT,
                  preset: str = "tiktok", target_seconds: int = 30, language: str = "id-ID") -> dict:
    """Review a user's video idea for AI-video pitfalls and return a ready-to-use improved prompt."""
    clean = (prompt or "").strip()
    if not clean:
        raise PlanError("prompt kosong")
    request = (
        f"Genre: {genre or 'auto'}\n"
        f"Platform preset: {preset}\n"
        f"Target duration: {int(target_seconds)} seconds\n"
        f"Language: {language}\n\n"
        f"User prompt:\n{clean}"
    )
    data = _ask_json(client, model, _PROMPT_REVIEW_SYSTEM, request, temperature=0.3)
    raw_issues = data.get("issues") if isinstance(data.get("issues"), list) else []
    issues = []
    for item in raw_issues[:5]:
        if isinstance(item, dict):
            title = str(item.get("title") or "").strip()[:120]
            detail = str(item.get("detail") or "").strip()[:300]
            if title or detail:
                issues.append({"title": title or detail[:60], "detail": detail})
        elif isinstance(item, str) and item.strip():
            issues.append({"title": item.strip()[:120], "detail": ""})
    improved = str(data.get("improved_prompt") or "").strip()[:8000] or clean
    ok = bool(data.get("ok")) if not issues else False
    if improved == clean and not issues:
        ok = True
    summary = str(data.get("summary") or "").strip()[:300]
    return {"ok": ok, "summary": summary, "issues": issues, "improved_prompt": improved}


_ENHANCE = """You are a senior AI video director. Expand the user's short video idea into a richer, production-ready brief
that an AI video app will later split into scenes (each scene is one 4-15 s clip made separately by a video model).

Keep everything the user decided exactly (subject, characters, place, topic, numbers, style, language, platform). Fill
in only what they left open, and choose it on purpose for the genre, platform and duration below.

Write the brief as short labelled lines, in this order:
1. Core theme: one line with the subject, the genre and the one thing the viewer must get.
2. Look: medium (live action, 3D animation, ...), lens feel (wide / normal / tele, shallow or deep focus), light (source,
   direction, time of day), colour palette and grade, texture (film grain, clean digital, clay). Concrete words only:
   never praise such as "epic", "stunning", "4K", "masterpiece" or "ultra realistic".
3. Camera: the default camera behaviour and its speed (locked-off, slow push-in, gentle handheld float) and why.
4. Beats: timed beats that add up to about {seconds} seconds, from a hook in the first 3 seconds to the ending; each beat
   names one visible physical action with its cause (what moves, what reacts).
5. Ending: the final image.
6. Priorities: "MUST:" what may never change (identity, counts, place), "SHOULD:" what matters for quality,
   "OPTIONAL:" nice extras the app may drop.

Avoid what AI video models get wrong: finger counting or hand signs, readable text or numbers on screen, more than four
people in one frame, if/else actions, multicoloured counted objects, a camera or tripod inside the scene.
Kids / learning ideas keep one locked-off front camera per round and objects placed one at a time.
Write the brief in the SAME language as the user's idea (camera terms may stay in English), 120-320 words.
Reply with JSON only: {{"enhanced_prompt": "...", "notes": ["1-4 short lines in the user's language: what you added"]}}"""


def enhance_prompt(client, model: str, *, prompt: str, genre: str = genres.DEFAULT, preset: str = "tiktok",
                   target_seconds: int = 30, language: str = "id-ID") -> dict:
    """A short idea turned into a structured brief: theme, look, camera, timed
    beats, ending and MUST / SHOULD / OPTIONAL priorities."""
    clean = (prompt or "").strip()
    if not clean:
        raise PlanError("prompt kosong")
    picked = genres.get(genre)
    request = (f"Genre: {picked.name if picked else 'auto (pick the best fit)'}\n"
               + (f"Genre look when the user named none: {picked.look}\n" if picked else "")
               + f"Platform preset: {preset}\nTarget duration: {int(target_seconds)} seconds\n"
               f"App language: {language}\n\nUser idea:\n{clean}")
    data = _ask_json(client, model, _ENHANCE.format(seconds=int(target_seconds)), request, temperature=0.5)
    enhanced = str(data.get("enhanced_prompt") or "").strip()[:8000]
    if not enhanced:
        raise PlanError("model tidak mengembalikan prompt yang diperkaya")
    notes = data.get("notes") if isinstance(data.get("notes"), list) else []
    return {"enhanced_prompt": enhanced, "notes": [str(n).strip()[:200] for n in notes if str(n).strip()][:4]}


_MUSIC = """You write prompts for AI music generators.
Write ONE English prompt for the instrumental background music of the video below: genre, mood, tempo in BPM,
main instruments, "instrumental, no vocals", the exact full length {length} ({total} seconds), and a short
structure with timestamps that follows the story beats, ending with a soft fade-out (no abrupt ending).
It must sit under a voice-over, so keep it uncluttered. {hint}
Reply with JSON only: {{"music_prompt": "..."}}"""


def music_prompt(client, model: str, *, title: str, scenes: list[dict], hint: str = "", genre: str = "") -> str:
    """Re-create only the music brief from the current storyboard, in the genre's
    music style unless the user's hint says otherwise."""
    picked = genres.get(genre)
    if picked and picked.id != "music_video":
        hint = f"{hint} (Genre: {picked.name}; its usual score: {picked.music}.)".strip()
    total = int(round(sum(float(s["duration"]) for s in scenes)))
    outline, cursor = [], 0.0
    for scene in scenes:
        outline.append(f"{cursor:.0f}-{cursor + float(scene['duration']):.0f}s: {scene['visual_prompt'][:160]}")
        cursor += float(scene["duration"])
    request = (f"Video title: {title or '-'}\nScenes:\n" + "\n".join(outline))
    instructions = _MUSIC.format(total=total, length=f"{total // 60}:{total % 60:02d}", hint=("Extra direction from the user: " + hint) if hint else "")
    data = _ask_json(client, model, instructions, request, temperature=0.7)
    prompt = str(data.get("music_prompt") or "").strip()
    if not prompt:
        raise PlanError("model tidak mengembalikan prompt musik")
    return prompt[:2000]


_SEASON = """You are the showrunner of a vertical short-drama series. Write the season outline for the series below,
whose episode 1 is already planned. {count} The season moves through these phases in order, each with at least one
episode: {phases}. {shape}
Each entry: "title" ({language}), "phase" (one of {phase_ids}), "summary" (English, 2-3 sentences: what happens) and
"cliffhanger" (English: the last image or question). Episode 1 is the one described below. Keep the cast and places.
Reply with JSON only: {{"series": {{"logline": "...", "episodes": [{{"title": "...", "phase": "opening", "summary": "...",
"cliffhanger": "..."}}]}}}}"""


def season_plan(client, model: str, *, idea: str, language: str, episodes: int, title: str,
                concept: dict | None, bible: dict | None) -> dict:
    """The season outline on its own, for when the storyboard call left it out
    (seen locally: a long storyboard reply dropped the "series" block)."""
    count = (f"Write exactly {episodes} episodes." if episodes > 1
             else "Choose how many episodes the story needs, between 3 and 12.")
    instructions = _SEASON.format(count=count, phases=genres.SEASON_PHASE_TEXT, shape=genres.EPISODE_SHAPE,
                                  language=language, phase_ids=", ".join(genres.SEASON_PHASES))
    request = (f"Series idea: {idea}\nEpisode 1: {title or '-'}\nEpisode 1 beats: "
               + json.dumps((concept or {}).get("beats") or [], ensure_ascii=False)
               + "\nCast and places: " + json.dumps(bible or {}, ensure_ascii=False))
    data = _ask_json(client, model, instructions, request, temperature=0.6)
    return series_outline(data.get("series") if isinstance(data.get("series"), dict) else data)


_SONG = """You are a songwriter for short educational videos. Write an original song whose lyrics follow the video scene by scene.
Lyrics language: {language}. Total length {length} ({total} seconds). Group scenes into sections
(e.g. Verse 1, Verse 2, Verse 3, Outro) with NO long instrumental intro, NO instrumental interlude/bridge between verses,
and NO long instrumental outro — keep vocals focused on teaching from start to finish!
Every lyric line has "t": the second (from 0) it starts, placed inside the time range of the scenes it describes,
at least 2.5 seconds apart, lines short and singable (max 9 words), with rhymes. Each scene's first line starts
at that scene's start second, so picture and words change together. Build each scene's lines from its text below
(when it is already a lyric, keep it nearly word for word) and keep the learning content 100% accurate: every letter
taught MUST start with that exact letter in {language} (never pair a letter with a word starting with a different letter),
and keep the same numbers, names and objects at the exact moment the scene shows them. Counting songs: every number gets its own line, in order (never two numbers on one line such as "dua tiga"), each counting line at least {{pace}} seconds after the one before, so one object can be set down per line; the counting starts by second 8 so every number fits before the outro; the words never make the counted objects move by themselves (no jumping, rolling, bouncing or flying objects).
Leave at most 2-3 seconds for a brief fade-out outro. {hint}
"style": English music style for the generator (genre, mood, tempo BPM, instruments).
"vocal": English vocal description (e.g. "cheerful young female vocal").
Reply with JSON only:
{{"style": "...", "vocal": "...", "sections": [{{"name": "Verse 1", "lines": [{{"t": 2, "text": "..."}}]}}]}}"""

_SONG_FIRST = """You are a songwriter for short educational videos. Write an original song from the video idea below; the video will
later be cut to this song. Lyrics language: {language}. Total length {length} ({total} seconds). Group the lines into
compact teaching verses (e.g. Verse 1, Verse 2, Closing) — NEVER include "[Intro (instrumental)]", "[Interlude]",
"[Bridge]", or "[Outro (instrumental)]" sections (AI music generators turn those markers into 30-50 second silent
instrumental solos that desync the rest of the video!). Keep vocals singing teaching lines continuously from second 2-4
until 3 seconds before the end, with at most 2-3 short lines per item so the song stays focused on active teaching with
minimal filler music outside the lesson. Every lyric line has "t": the second (from 0) it starts, at least 2.5 seconds
apart, lines short and singable (max 9 words), with rhymes. Each line names something shown on screen and keeps learning
content 100% accurate (every taught letter MUST start with that exact letter in {language} — e.g. Indonesian A=Angsa,
B=Bebek, C=Cicak, D=Dinosaurus, E=Elang, F=Flamingo, G=Gajah, H=Harimau). Counting songs: every number gets its own line, in order (never two numbers on one line such as "dua tiga"), each counting line at least {{pace}} seconds after the one before, so one object can be set down per line; the counting starts by second 8 so every number fits before the outro; the words never make the counted objects move by themselves (no jumping, rolling, bouncing or flying objects). Leave at most 2-3 seconds for a soft fade-out ending. {hint}
"style": English music style for the generator (genre, mood, tempo BPM, instruments).
"vocal": English vocal description (e.g. "cheerful young female vocal").
Reply with JSON only:
{{"style": "...", "vocal": "...", "sections": [{{"name": "Verse 1", "lines": [{{"t": 2, "text": "..."}}]}}]}}"""

_LRC_RE = re.compile(r"^\[(\d+):(\d{1,2}(?:\.\d+)?)\]\s*(.*)$")


def _clock(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def song_plan(client, model: str, *, title: str, scenes: list[dict], language: str, hint: str = "") -> dict:
    """Lyrics (timed to the scenes) + a ready-to-paste song prompt.

    Returns ``{"lyrics": "<LRC text>", "music_prompt": "..."}``. The LRC text
    keeps section headers (``[Verse 1]``) and timed lines (``[0:12] …``); it is
    what the user edits and what the subtitles are built from.
    """
    total = int(round(sum(float(s["duration"]) for s in scenes)))
    outline, cursor = [], 0.0
    for scene in scenes:
        end = cursor + float(scene["duration"])
        outline.append(f"{cursor:.0f}-{end:.0f}s: {scene.get('narration') or scene['visual_prompt'][:160]}")
        cursor = end
    instructions = _SONG.format(language=language, length=_clock(total), total=total, pace=COUNT_PACE,
                                hint=("Extra direction from the user: " + hint) if hint else "")
    data = _ask_json(client, model, instructions, f"Video title: {title or '-'}\nScenes:\n" + "\n".join(outline),
                     temperature=0.8)
    return _song_result(data, total)


COUNT_PACE = 3  # seconds per sung counting step: one take-and-place movement plus a beat to see it
_COUNT_RANGE_RE = re.compile(r"\b(\d{1,2}|" + "|".join(
    "satu dua tiga empat lima enam tujuh delapan sembilan sepuluh one two three four five six seven eight nine "
    "ten".split()) + r")\s*(?:-|–|—|sampai|hingga|ke|to|until|through)\s*(\d{1,2}|" + "|".join(
    "dua tiga empat lima enam tujuh delapan sembilan sepuluh two three four five six seven eight nine ten".split())
    + r")\b", re.I)
_WORD_VALUES = {w: i for i, w in enumerate("nol satu dua tiga empat lima enam tujuh delapan sembilan sepuluh".split())}
_WORD_VALUES.update({w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())})


def counting_seconds(idea: str) -> int:
    """Shortest song that can count the range an idea asks for ("1 - 10", "satu
    sampai sepuluh") at :data:`COUNT_PACE` plus an intro and an outro; 0 when the
    idea counts nothing. Seen locally: 1-10 squeezed into 15 s of a 30 s song put
    two numbers on each line and five placings into one clip."""
    found = counting_range(idea)
    if not found:
        return 0
    low, high = found
    steps = high - low + (1 if low > 0 else 0)
    return steps * COUNT_PACE + 12 if 2 <= steps <= 20 else 0


def song_from_idea(client, model: str, *, idea: str, language: str, seconds: int, hint: str = "") -> dict:
    """Lyrics + song prompt written before any scene exists (same result as
    :func:`song_plan`), for the flow where the scenes follow the song."""
    seconds = max(seconds, counting_seconds(idea))
    instructions = _SONG_FIRST.format(language=language, length=_clock(seconds), total=seconds, pace=COUNT_PACE,
                                      hint=("Extra direction from the user: " + hint) if hint else "")
    request = "Video idea: " + idea
    song = _song_result(_ask_json(client, model, instructions, request, temperature=0.8), seconds)
    want = counting_range(idea)
    crowded = crowded_counting(song["lyrics"], seconds, want)
    if crowded:  # one more try with the problem named; the first song is kept if it is no better
        retry = _song_result(_ask_json(client, model, instructions, f"{request}\n\nYour previous lyrics:\n"
                                       f"{song['lyrics']}\n\nFix this and write the song again: {crowded}",
                                       temperature=0.6), seconds)
        left = crowded_counting(retry["lyrics"], seconds, want)
        if not left or ("never sung" not in left and len(left) < len(crowded)):
            song = retry
    return song


def counting_range(idea: str) -> tuple[int, int] | None:
    """(first, last) number of the range an idea counts ("1 - 10" → (1, 10))."""
    found = _COUNT_RANGE_RE.search(idea or "")
    if not found:
        return None
    low, high = (int(v) if v.isdigit() else _WORD_VALUES[v.lower()] for v in found.groups())
    return (low, high) if low < high else None


def crowded_counting(lyrics: str, total: float, want: tuple[int, int] | None = None) -> str:
    """What makes a counting song too fast to film ("" when nothing): two counting
    numbers sung closer than :data:`COUNT_PACE` (also two on one line), a count
    sung in the last seconds where no object can be set down any more, or (with
    ``want``) a number of the asked range that is never sung."""
    steps = [t for t, _ in step_lines(lyrics)]
    close = [(a, b) for a, b in zip(steps, steps[1:]) if b - a < COUNT_PACE - 0.5]
    late = [t for t in steps if t > total - AFTER_LAST_STEP]
    problems = []
    if want:
        sung = {int(w) if w.isdigit() else _NUMBER_VALUES[w.lower()]
                for _, text in _timed_lines(lyrics) for w in _SUNG_NUMBER_RE.findall(text or "")}
        missing = [n for n in range(max(1, want[0]), want[1] + 1) if n not in sung]
        if missing:
            problems.append(f"the count must reach {want[1]}: numbers {missing} are never sung")
    if close:
        problems.append(f"{len(close)} counting number(s) follow the previous one by less than {COUNT_PACE} seconds "
                        "(one number per line, each line its own placing)")
    if late:
        problems.append("the last number is sung too close to the end; start counting earlier")
    return "; ".join(problems)


def _song_result(data: dict, total: int) -> dict:
    blocks: list[str] = []
    last_t = -1.0
    for section in data.get("sections") or []:
        lines = []
        for line in section.get("lines") or []:
            try:
                t = float(line.get("t"))
            except (TypeError, ValueError, AttributeError):
                continue
            text = str(line.get("text") or "").strip()
            if not text or t <= last_t or t >= total:
                continue
            last_t = t
            lines.append(f"[{_clock(t)}] {text}")
        name = str(section.get("name") or "").strip()
        if lines or "intro" in name.lower() or "outro" in name.lower():
            blocks.append("\n".join([f"[{name}]" if name else "", *lines]).strip())
    lyrics = "\n\n".join(b for b in blocks if b)
    if not re.search(r"^\[\d+:\d", lyrics, re.M):
        raise PlanError("model tidak mengembalikan lirik bertimestamp")
    return {"lyrics": lyrics[:6000], "music_prompt": song_prompt(
        style=str(data.get("style") or "").strip(), vocal=str(data.get("vocal") or "").strip(),
        lyrics=lyrics, total=total)}


def song_prompt(*, style: str, vocal: str, lyrics: str, total: int) -> str:
    """Prompt for any AI music generator: style + vocal + exact length + timestamped lyrics."""
    head = ", ".join(p for p in (style, vocal) if p)
    return (f"{head}. Full song, exact total length {_clock(total)} ({total} seconds), sing each lyric line steadily "
            "at its timestamp. Continuous vocals from start to finish: very brief 2-second intro only, NO instrumental "
            "solo, NO instrumental interlude or musical break between verses, NO long outro — sing every verse back to "
            f"back at a steady tempo with a gentle 2-second fade-out ending.\n\nLyrics:\n{lyrics}")[:6000]


def _timed_lines(lyrics: str) -> list[tuple[float, str]]:
    """Sorted ``(second, text)`` of LRC lines; a timestamp with no text marks
    where the singing stops."""
    timed = []
    for raw in (lyrics or "").splitlines():
        match = _LRC_RE.match(raw.strip())
        if match:
            timed.append((int(match.group(1)) * 60 + float(match.group(2)), match.group(3).strip()))
    return sorted(timed, key=lambda item: item[0])


SONG_FADE_SECONDS = 2.0  # music left to fade out after the last sung word


PLACING_LEAD = 1.5  # seconds a placing scene starts before its first sung number
LEAD_KEEP = 1.0  # seconds the scene before keeps after its own last sung number


def _lead_placings(edges: list[float], ordered: list[dict], lyrics: str) -> None:
    """Move each cut into a scene that opens on a sung counting step
    ``PLACING_LEAD`` seconds earlier (in place). Seen live (muse, 2026-11-27): a
    clip starting on its sung "satu" set the ball down 2-3 s late, since the hand
    has to reach the basket first. The scene before gives the time up, never more
    than leaves it ``LEAD_KEEP`` after its own last step and 1 s in all."""
    steps = [t for t, _ in step_lines(lyrics)]
    for i in range(1, len(edges)):
        scene = ordered[i] if i < len(ordered) else None
        edge = edges[i]
        if not scene or not moves_objects(scene.get("visual_prompt") or ""):
            continue
        if not any(edge - 0.25 <= t < edge + PLACING_LEAD for t in steps):
            continue
        earliest = edges[i - 1] + 1.0
        own = [t for t in steps if edges[i - 1] - 0.25 <= t < edge - 0.25]
        if own:
            earliest = max(earliest, own[-1] + LEAD_KEEP)
        first = min(t for t in steps if t >= edge - 0.25)
        edges[i] = round(max(earliest, min(edge, first - PLACING_LEAD)), 3)


def song_lengths(scenes: list[dict], lyrics: str, music_seconds: float | None = None) -> list[float] | None:
    """Scene lengths that put each cut on the sung line nearest its planned start,
    the same timestamps the subtitles use. A scene with no line near it keeps its
    planned start. The video ends after the last sung word when an empty timed
    line marks it, else with the song (``music_seconds``), else as planned.
    ``None`` without timed lyrics or when the song is too short for the scenes."""
    timed = _timed_lines(lyrics)
    lines = [t for t, text in timed if text]
    ordered = sorted(scenes, key=lambda s: s["idx"])
    if not lines or not ordered:
        return None
    planned = [float(s.get("duration") or 0) for s in ordered]
    edges, at = [0.0], 0.0
    for before, length in zip(planned, planned[1:]):
        at += before
        near = [t for t in lines if abs(t - at) <= min(before, length) / 2 and t > edges[-1]]
        edges.append(min(near, key=lambda t: abs(t - at)) if near else at)
    _lead_placings(edges, ordered, lyrics)
    if not timed[-1][1]:
        end = timed[-1][0] + SONG_FADE_SECONDS
        end = min(end, music_seconds) if music_seconds else end
    else:
        end = music_seconds or sum(planned)
    edges.append(end)
    lengths = [round(b - a, 3) for a, b in zip(edges, edges[1:])]
    return lengths if min(lengths) >= 1.0 else None


_COUNT_WORDS = re.compile(r"\b(?:\d+|satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh|"
                          r"one|two|three|four|five|six|seven|eight|nine|ten)\b", re.I)


_NUMBER_VALUES = {w: i for i, w in enumerate(
    "nol satu dua tiga empat lima enam tujuh delapan sembilan sepuluh".split())}
_NUMBER_VALUES.update({w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())})
_SUNG_NUMBER_RE = re.compile(r"\b(\d+|" + "|".join(_NUMBER_VALUES) + r")\b", re.I)
AFTER_LAST_STEP = 2.5  # seconds a clip runs on after its last placing is sung
MIN_LEAD = 2.0  # seconds; a shorter stretch before a counting step is filmed with it


def step_lines(lyrics: str) -> list[tuple[float, int]]:
    """``(second, run)`` of the sung lines that bring a count one higher ("Ambil
    lagi, tiga apel" after "dua apel"); a "satu" starts a new run. A number that
    repeats ("Lima apel di meja" after "lima apel") or names something else ("dua
    murid" before any counting) is no step."""
    out, previous, run = [], None, -1
    timed = [(t, text) for t, text in _timed_lines(lyrics) if text]
    for i, (t, text) in enumerate(timed):
        values = [int(w) if w.isdigit() else _NUMBER_VALUES[w.lower()] for w in _SUNG_NUMBER_RE.findall(text)]
        # "Dua tiga bola" sings two steps in one line: they share the line's time
        gap = (timed[i + 1][0] - t) if i + 1 < len(timed) else float(COUNT_PACE)
        steps_here = []
        for j, value in enumerate(values):
            if j and value == values[j - 1]:
                continue  # "Ambil satu, satu apel" sings one step
            if value == 1 or (previous is not None and value == previous + 1):
                if value == 1:
                    run += 1
                steps_here.append(max(run, 0))
            previous = value
        for k, step_run in enumerate(steps_here):
            out.append((round(t + k * gap / len(steps_here), 3), step_run))
    return out


def placing_times(lyrics: str, start: float, end: float) -> list[float]:
    """Seconds from a clip's start at which a counting step is sung in it."""
    return [round(t - start, 3) for t, _ in step_lines(lyrics) if start - 0.25 <= t < end - 0.25]


def lyric_parts(lyrics: str, total: float, clip_seconds: int, fixed: bool = False) -> list[tuple[float, float, str]]:
    """The song cut into clip-sized parts ``(start, end, words)``. Cuts fall on
    the start of a sung line when one fits; a long instrumental stretch is split
    evenly by clip length. A tail too short to film joins the part before it.

    Counting steps (see :func:`step_lines`) start their own part and a part holds
    at most :func:`count_steps` of them, spread evenly with the smaller share first
    (0-5 in clips of 8+ s: 0-2, then 2-5, the second drawn from the first's checked
    end). Short clips keep one step each (seen live: two placings in a 5 s clip
    lost an apple). ``fixed``: the video model makes one clip length only, so each
    counting part takes as many steps as fit (0-10 in 10 s clips: 1-3, 4-6, 7-9, 10);
    an even split left 6 s parts the 10 s clips overran by 4 s each."""
    timed = _timed_lines(lyrics)
    lines = [(t, text) for t, text in timed if text and t < total]
    if not lines or total <= 0:
        return []
    shortest = min_clip_seconds(clip_seconds)
    most = count_steps(clip_seconds)
    steps = [(t, run) for t, run in step_lines(lyrics) if t < total]

    def counting_part(start: float, first: float) -> tuple[float | None, float, float | None]:
        """For a part opening with the step at ``first``: ``(end, None, None)`` when
        it ends on a later step of its run, else ``(None, floor, ceiling)``: it
        ends on a line after ``floor`` (its last step) and by ``ceiling`` (the next
        step it must leave to another part)."""
        run_id = next(r for t, r in steps if t >= first - 1e-6)
        run = [t for t, r in steps if r == run_id and t >= first - 1e-6]
        after = [t for t, r in steps if r != run_id and t > first]
        per = most if fixed else len(run) // -(-len(run) // most)  # even shares, the smaller one first
        while per >= 1:
            if per < len(run):
                if run[per] - start <= clip_seconds:
                    return run[per], start, None
            elif min(total, start + clip_seconds) - run[-1] >= AFTER_LAST_STEP:
                return None, run[-1], after[0] if after else None
            per -= 1
        return None, first, run[1] if len(run) > 1 else (after[0] if after else None)

    edges = [0.0]
    while True:
        start = edges[-1]
        ahead = [t for t, _ in steps if t >= start - 1e-6]
        floor, ceiling = start, None
        if ahead and ahead[0] - start < MIN_LEAD:  # the part opens with a counting step
            end, floor, ceiling = counting_part(start, ahead[0])
            if end is not None:
                edges.append(end)
                continue
        elif ahead and ahead[0] - start <= clip_seconds:  # the steps start their own part
            edges.append(ahead[0])
            continue
        elif ahead:
            ceiling = ahead[0]
        if ceiling is not None and ceiling - start <= clip_seconds:
            edges.append(ceiling)
            continue
        if total - start <= clip_seconds:
            break
        fits = [t for t, _ in lines if floor < t <= start + clip_seconds]
        edges.append(fits[-1] if fits else start + clip_seconds)
    if len(edges) > 1 and total - edges[-1] < shortest:
        edges.pop()
    edges.append(float(total))
    return [(a, b, " ".join(text for t, text in lines if a <= t < b)) for a, b in zip(edges, edges[1:])]


def fit_lengths(durations: list[float], total: float) -> list[float]:
    """Planned scene lengths scaled to fill ``total`` seconds (no timed lyrics to
    follow: the video still lasts exactly as long as the song)."""
    planned = sum(durations) or 1.0
    return [round(d * total / planned, 3) for d in durations]


def parse_lyrics(lyrics: str, total: float, max_line: float = 6.0) -> list[tuple[float, float, str]]:
    """Timed lines from LRC text → cues ``(start, end, text)``; a cue lasts
    until the next line (max ``max_line`` seconds). Section headers are skipped."""
    timed = _timed_lines(lyrics)
    cues = []
    for i, (start, text) in enumerate(timed):
        if start >= total:
            break
        if not text:
            continue
        nxt = timed[i + 1][0] if i + 1 < len(timed) else total
        cues.append((round(start, 3), round(min(nxt, start + max_line, total), 3), text))
    return cues


def is_song(options: dict) -> bool:
    return options.get("music_style") == "song" and options.get("music_mode") != "none"


def scene_prompt_sizes(options: dict, scenes: list[dict]) -> list[tuple[int, int]]:
    """Per scene (in ``idx`` order): ``(full, essential)`` length of the clip prompt
    the render would send — essential = with every optional piece dropped. An
    estimate for the editor: song timing comes from the lyrics and planned lengths
    (the render may also use the music file), and a scene counts as seeded when
    continuity would chain it."""
    ordered = sorted(scenes, key=lambda s: s["idx"])
    continuity, bible = bool(options.get("continuity")), has_bible(options)
    lengths = [float(s.get("duration") or 0) for s in ordered]
    if is_song(options):
        lengths = song_lengths(ordered, options.get("lyrics") or "") or lengths
    sizes, start = [], 0.0
    for i, scene in enumerate(ordered):
        sung = sung_direction(options, start, start + lengths[i]) if is_song(options) else ""
        start += lengths[i]
        seeded = continuity and i > 0 and (bool(scene.get("continues")) or not bible)
        parts = clip_prompt_parts(options, scene["visual_prompt"], sung=sung, seeded=seeded,
                                  previous=ordered[i - 1]["visual_prompt"] if i else "",
                                  correction=scene.get("correction") or "", location=scene.get("location") or "")
        sizes.append(prompt_sizes(parts))
    return sizes
