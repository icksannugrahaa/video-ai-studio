"""Genre templates for the planner: story structure, shot direction, look,
narration and music per kind of video.

Each genre is pasted into the planner prompt, so scenes, camera work, light,
voice-over and the music brief follow the genre the user picked (or the one
the planner picks for ``auto``). Story genres can be planned as a series:
the season outline runs through :data:`SEASON_PHASES` and every episode has
the micro-drama shape (hook, setup, turn, escalation, cliffhanger).

Sources the structures are rewritten from (2026-11): micro-drama episode
skeleton and season batches (morphic.com microdrama guide, jnMetaCode/
ai-shortfilm-prompts micro-drama template), kids' video repetition and recap
(insmind.com), short-form ad formats (TikTok creative best practices).
"""

from __future__ import annotations

from dataclasses import dataclass

# How a season of a story genre moves, spread over its episodes in this order.
SEASON_PHASES = ("opening", "search", "discovery", "climax", "ending")
SEASON_PHASE_TEXT = ("opening (the world, the cast and what they want; the inciting event), "
                     "search (they go after the problem, obstacles and secrets pile up), "
                     "discovery (the truth or the real problem comes out and changes everything), "
                     "climax (the decisive confrontation or choice, the highest stakes), "
                     "ending (the consequence and the new balance; the last episode resolves the story)")

EPISODE_SHAPE = ("Every episode follows the vertical micro-drama shape: HOOK in the first 3 seconds (start inside the "
                 "conflict: a face, a shocking action or line, a reveal mid-action, never a slow establishing shot), "
                 "SETUP (make the stakes clear fast), ONE TURN (a reveal, a betrayal or a choice that changes the "
                 "situation), ESCALATION (the turn makes things worse) and a CLIFFHANGER in the last seconds (cut on "
                 "an unanswered question or a frozen reaction, never on a neat resolution). Only the final episode "
                 "ends with the resolution instead of a cliffhanger.")


@dataclass(frozen=True)
class Genre:
    id: str
    name: str            # English, for the planner
    story: bool          # a told story with characters (can be a series)
    teaching: bool       # shows counts / facts on screen (counting rules apply)
    structure: str       # beats of one video
    direction: str       # shot grammar, camera, pacing, acting
    look: str            # default visual style when the user named none
    narration: str       # what the voice-over is
    music: str           # brief for the music prompt
    transition: float    # default crossfade seconds between places (0 = hard cut)


GENRES: dict[str, Genre] = {g.id: g for g in (
    Genre(
        "drama", "Drama (romance, family, CEO / contract-marriage, revenge, micro-drama)", True, False,
        "Five acts, each with several scenes, never skipped: OPENING (who they are, what they want and the pressure "
        "on them, before the main event), SEARCH (they deal with the problem; tension, obstacles and small hints), "
        "DISCOVERY (a secret or a feeling comes out and changes the relationship), CLIMAX (the confrontation or "
        "decision with the highest emotion), ENDING (the consequence; a quiet final image). Build to the key event: "
        "show why it matters before it happens (e.g. the debt and the pressure before the contract is signed).",
        "Faces carry the emotion. Film each location as one run of continuing shots from ONE angle that keeps the "
        "faces readable (a two-shot or a three-quarter over-the-shoulder, each person always on the same side of the "
        "frame) and change the framing by moving the camera: a slow push-in to a close-up as tension rises, a slow "
        "arc or pan to the person who reacts, a push-in onto the object that matters (a contract, a ring, a phone "
        "message). Restrained, real acting: a "
        "tight jaw, a held breath, eyes that look away, a hand that stops; never theatrical. Let moments breathe.",
        "cinematic live-action drama on a 35mm lens, motivated soft key light with practical lamps, real skin texture, "
        "restrained teal-and-warm grade, shallow depth of field, subtle film grain",
        "a narrator telling the story in short, emotional present-tense lines, with at most one short quoted line of "
        "dialogue per scene in quotation marks (\"...\" said by the named character); leave silence for strong looks",
        "cinematic drama score: piano, strings and cello; tense and quiet in the opening, rising through the search, "
        "a held, emotional climax and a gentle resolution; 60-80 BPM, instrumental, no vocals",
        0.5),
    Genre(
        "comedy", "Comedy (skit, sitcom, slice of life)", True, False,
        "Setup (a normal situation and what the character wants), escalation (each attempt goes more wrong, three "
        "beats rising), PUNCHLINE (the unexpected reversal) and a short tag (a final reaction that lands a second "
        "laugh). Every scene earns a laugh or sets one up.",
        "Bright, readable framing with the faces and the gag both in view; medium and wide two-shots so the reaction "
        "and the cause share the frame; quick cuts on the reaction; snappy timing, exaggerated but believable "
        "physical reactions (a double take, a frozen smile, a slow turn to camera).",
        "bright high-key lighting, saturated cheerful colours, clean sharp image, natural skin tones",
        "a playful narrator or the character's inner voice with quick, punchy lines and comic timing; short quoted "
        "lines are welcome",
        "playful comedic score: pizzicato strings, ukulele or marimba, light percussion, quirky stops on the gags, "
        "100-130 BPM, instrumental, no vocals",
        0.0),
    Genre(
        "horror", "Horror", True, False,
        "Normal life with one wrong detail, dread building scene by scene (sounds, things moved, glimpses), a false "
        "relief, the SCARE (the threat shown, briefly), and an ending that leaves the threat alive.",
        "Low-key lighting with deep shadows, tight framing that hides what is behind the character, slow creeping "
        "dolly moves, long held shots before the scare, point-of-view shots, the threat only half seen in "
        "backgrounds, doorways and reflections. Real fear in the acting: shallow breathing, frozen stillness.",
        "dark cinematic horror look, low-key light, cold desaturated green-blue grade, heavy shadows, film grain",
        "a low, tense narrator with short sentences, whispering the dread; silence before the scare",
        "dark ambient horror score: drones, low strings, sub bass hits, creaking textures, silence before stingers, "
        "50-70 BPM, instrumental, no vocals",
        0.5),
    Genre(
        "thriller", "Thriller / mystery / detective", True, False,
        "A hook crime or puzzle, investigation (clues found one by one, each scene adds a clue or a suspect), a twist "
        "that reframes the clues, the confrontation, and the reveal of the truth (or a cliffhanger in a series).",
        "Controlled, precise camera: slow push-ins on clues, inserts of the clue objects, over-the-shoulder shots, "
        "hard side light, characters framed by doorways and glass; tension from stillness and glances.",
        "neo-noir thriller look, hard side light, deep shadows, cold teal grade with amber practicals, sharp contrast",
        "a calm, precise narrator that names each clue and asks the question the viewer should hold",
        "suspense score: pulsing synth bass, ticking percussion, tense strings, building ostinato, 80-100 BPM, "
        "instrumental, no vocals",
        0.5),
    Genre(
        "action", "Action / adventure", True, False,
        "An urgent goal in the first seconds, the chase or mission (each scene a new obstacle), a setback, the big "
        "set-piece, the victory or escape, and a final beat.",
        "Dynamic camera with motivated movement: tracking shots, low angles, fast handheld in the fight or chase, "
        "clear geography so the viewer always knows who is where, hard cuts on impacts, one clear action per shot.",
        "high-contrast action look, punchy saturated grade, sharp motion with natural motion blur, dramatic backlight",
        "an energetic narrator with short, driving lines",
        "epic action score: driving percussion, brass hits, low strings ostinato, 120-150 BPM, instrumental, no vocals",
        0.0),
    Genre(
        "fantasy", "Fantasy / legend / folklore / epic", True, False,
        "The ordinary world and the call (a legend, a quest or a curse), the journey with trials, the dark moment, the "
        "magical climax, the return changed.",
        "Grand wide shots for the world and its wonders, then intimate close-ups on the hero; slow crane and dolly "
        "moves, light that feels magical but motivated (glowing objects, shafts of light, firelight).",
        "epic fantasy film look, volumetric light, rich jewel-tone grade, atmospheric haze, detailed textures",
        "a storyteller voice like a legend told aloud, warm and solemn",
        "orchestral fantasy score: choir pads, strings, harp, ethnic flutes or gamelan where the story belongs, "
        "70-100 BPM, instrumental, no vocals",
        0.5),
    Genre(
        "fable", "Children's story / fable / fairy tale (dongeng)", True, False,
        "Three parts: OPENING (meet the character and their world, a warm hook), the PROBLEM AND CLIMAX (what goes "
        "wrong and how the character solves it, the exciting moment), and the ENDING with the lesson shown, not "
        "preached. Simple cause and effect a young child can follow.",
        "Clear, friendly framing at the child's eye level, medium shots so faces and actions read, gentle camera "
        "moves, big readable expressions, one action at a time.",
        "stylized 3D animated feature look, soft global illumination, warm pastel grade, rounded friendly shapes",
        "a warm storyteller voice for children, short simple sentences, a little repetition",
        "gentle storybook score: celesta, glockenspiel, soft strings, light woodwinds, 80-100 BPM, instrumental, "
        "no vocals",
        0.5),
    Genre(
        "kids", "Kids learning (counting, letters, colours, habits)", False, True,
        "Three parts only: OPENING (a short, happy hook that says what we will learn), the CORE (the lesson step by "
        "step, each step its own scene with repetition: show it, say it), and the ENDING (a recap of everything "
        "learned and a cheerful goodbye).",
        "Bright, simple, uncluttered framing, the objects large and centred, the camera mostly still, cheerful "
        "expressive characters, one thing happening at a time so a young child can follow.",
        "bright 3D animated kids look, soft even lighting, saturated cheerful colours, rounded friendly shapes",
        "a cheerful teacher voice for young children, short sentences that name exactly what is on screen and repeat it",
        "cheerful children's music: ukulele, xylophone, hand claps, light percussion, 100-120 BPM, instrumental, "
        "no vocals",
        0.5),
    Genre(
        "explainer", "Explainer / education (science, how it works, facts)", False, True,
        "A question or surprising fact as the hook, the explanation in clear steps (one idea per scene, each shown as a "
        "concrete visual), an example from daily life, and a short recap that answers the hook.",
        "Clean, well-lit framing that shows the process, close-ups on the thing being explained, simple motivated "
        "camera moves, visual metaphors that make the idea concrete.",
        "clean bright documentary look, soft daylight, natural colours, crisp detail",
        "a friendly, clear explainer voice; each sentence matches the picture on screen",
        "light curious background music: soft synth plucks, marimba, light beat, 90-110 BPM, instrumental, no vocals",
        0.5),
    Genre(
        "documentary", "Documentary / history / biography", False, False,
        "A strong opening image and question, the context, the key events in order (each scene one moment), the "
        "turning point, and the legacy or what it means today.",
        "Observational camera: slow pans and push-ins over places and objects, natural candid moments, archival-feeling "
        "recreations for the past, establishing wides of real places.",
        "naturalistic documentary look, available light, muted realistic grade, real textures",
        "a calm, authoritative documentary narrator, factual and vivid",
        "documentary score: ambient piano, warm strings, subtle percussion, 70-90 BPM, instrumental, no vocals",
        1.0),
    Genre(
        "ad", "Product ad / promo / commercial", False, False,
        "HOOK (the problem or the result in the first 2 seconds), the PROBLEM felt by a relatable person, the PRODUCT "
        "as the solution, a DEMO of it working (close details), the BENEFIT and the happy result, and a clear call to "
        "action shown by the final hero shot of the product.",
        "Polished commercial camera: smooth slider and orbit moves, macro close-ups of the product and its details, "
        "clean hero shots, the product always shown the same (same colour, shape and branding position).",
        "premium commercial look, clean studio or lifestyle light, glossy highlights, vibrant but true colours",
        "a confident, friendly announcer voice with short benefit-led lines and a clear call to action at the end",
        "upbeat commercial music: modern pop beat, bright synths, claps, 110-125 BPM, instrumental, no vocals",
        0.0),
    Genre(
        "inspirational", "Motivational / storytime / life lesson", True, False,
        "The low point (who the person is and what they struggle with), the struggle in a few honest moments, the "
        "turning point, the effort, and the lesson in the final image.",
        "Intimate handheld close-ups on the face and hands, silhouettes against windows, golden-hour wides for hope, "
        "the light warming up as the story turns.",
        "warm cinematic look, natural window light and golden hour, soft contrast, real skin texture",
        "an honest first-person or narrator voice, short reflective lines that build to the lesson",
        "inspirational score: piano, swelling strings, soft percussion that builds, 70-90 BPM, instrumental, no vocals",
        0.5),
    Genre(
        "travel", "Travel / culinary / lifestyle vlog", False, False,
        "A hook shot of the best moment, arrival, the highlights one per scene (places, food, people), a personal "
        "moment, and a golden closing shot.",
        "Vlog-like camera: smooth gimbal walks, wide establishing shots of real landmarks, close-ups of food and "
        "details, quick energetic rhythm.",
        "vibrant travel film look, natural sunlight, warm saturated grade, crisp detail",
        "an enthusiastic host voice describing what is seen and tasted",
        "upbeat travel music: acoustic guitar, light beat, local instruments of the place, 100-120 BPM, instrumental, "
        "no vocals",
        0.5),
    Genre(
        "music_video", "Music video (a sung song)", False, False,
        "Follow the song: verses tell the story or show the place, the chorus returns to the strongest image with "
        "more energy, the bridge changes the setting or the mood, and the last chorus is the peak.",
        "Movement on the beat: the camera and the performers move with the rhythm, cuts land on the beat, "
        "performance shots alternate with story shots.",
        "stylish music video look, bold coloured light, strong contrast, polished image",
        "the sung lyrics",
        "a full song with vocals in the style the idea asks for",
        0.0),
)}

DEFAULT = "auto"


def get(genre_id: str | None) -> Genre | None:
    return GENRES.get((genre_id or "").strip().lower())


def series_capable(genre_id: str | None) -> bool:
    genre = get(genre_id)
    return bool(genre and genre.story)


def block(genre_id: str | None) -> str:
    """The genre rules for the planner prompt (``auto``: pick one)."""
    genre = get(genre_id)
    if genre is None:
        listed = "\n".join(f"- {g.id}: {g.name}. Structure: {g.structure}" for g in GENRES.values())
        return ("Pick the ONE genre below that fits the idea best (a story with characters is never \"kids\" or "
                "\"explainer\"), write its id in \"genre\", and follow its structure; direct the camera, light, "
                "voice-over and music the way that genre is made:\n" + listed)
    return (f"Genre: {genre.name}. Write \"genre\": \"{genre.id}\".\n"
            f"Structure: {genre.structure}\n"
            f"Direction: {genre.direction}\n"
            f"Look, when the user named no style: {genre.look}.\n"
            f"Voice-over: {genre.narration}.\n"
            f"Music: {genre.music}.")


def public_list() -> list[dict]:
    return [{"id": DEFAULT, "series": True, "transition": 0.5}] + [
        {"id": g.id, "series": g.story, "transition": g.transition} for g in GENRES.values()]
