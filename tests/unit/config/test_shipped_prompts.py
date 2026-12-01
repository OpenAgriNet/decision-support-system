"""The shipped prompt templates, rendered through the real registry.

These assertions lived beside each core service while the prompt text lived in
code. The text is configuration now (``prompts/``, named by
``configs/prompts.yaml``), so its regression tests live at the config layer —
each one still pins a fact a live model was once observed to need, so editing
a template out from under the model fails here, not in production.

English only, deliberately: ``en`` is the fallback every turn can land on, so
it is the one version whose content is a contract. Other languages are a
deployment's (and the eval's) business; here we only check they load, carry
the same placeholders (the loader enforces that), and keep the tokens that
must survive translation.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dss.config.capability_tools_service import (
    CapabilityToolsService,
    build_capability_tools_service,
)
from dss.config.prompt_service import PromptService, build_prompt_service
from dss.core.forms.models import FormContext, FormReference
from dss.core.intent.models import (
    ClassifiedAsk,
    InteractionType,
    OpenAskBrief,
    OpenFieldBrief,
    Scheme,
    SchemeEntry,
    SubjectCategory,
)
from dss.core.planner.models import Identity
from dss.core.planner.prompt import answers_section, asks_section, guidance_section
from dss.core.shared.language import ENGLISH, LanguageTag
from dss.core.shared.models import ConversationMessage
from dss.ports.prompts import PromptIdentifier

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _service() -> PromptService:
    return build_prompt_service(_REPO_ROOT / "configs" / "prompts.yaml")


def _capability_tools() -> CapabilityToolsService:
    return build_capability_tools_service(_REPO_ROOT / "capability_tools")


def _intent_prompt(
    history: tuple[ConversationMessage, ...] = (),
    schemes: tuple[SchemeEntry, ...] = (),
    *,
    lang: str = "en",
    open_asks: tuple[OpenAskBrief, ...] = (),
) -> str:
    return _service().get_prompt(
        PromptIdentifier.INTENT,
        lang=LanguageTag(lang),
        placeholder_values={
            "categories": ", ".join(c.value for c in SubjectCategory),
            "interactions": ", ".join(i.value for i in InteractionType),
            "history": history,
            "schemes": schemes,
            "open_asks": open_asks,
        },
    )


def _planner_prompt(**overrides) -> str:
    identity = Identity(
        name="Kisan Mitra",
        persona="A calm, practical farm advisor.",
        boundaries="Never gives financial or legal advice.",
    )
    kwargs = {
        "identity_name": identity.name,
        "identity_persona": identity.persona,
        "identity_boundaries": identity.boundaries,
        "guidance_section": guidance_section(()),
        "asks_section": asks_section(()),
        "answers_section": answers_section({}),
        "today": "2026-11-23 (Monday)",
    } | overrides
    return _service().get_prompt(
        PromptIdentifier.PLANNER, lang=LanguageTag("en"), placeholder_values=kwargs
    )


def _composer_prompt() -> str:
    return _service().get_prompt(
        PromptIdentifier.COMPOSER,
        lang=LanguageTag("en"),
        placeholder_values={
            "name": "Kisan Mitra",
            "persona": "A calm, practical farm advisor.",
            "boundaries": "Never gives financial or legal advice.",
            "target_lang": "en",
        },
    )


def test_composer_prompt_says_a_status_in_plain_words_without_the_ticket() -> None:
    """A status read comes back as a code and with the values the farmer
    typed stripped; the composer must not echo either back as raw data."""

    prompt = _composer_prompt()

    assert "status of a complaint that was read" in prompt
    assert '`UnderReview` is "under review"' in prompt
    assert "Never\nrepeat the phone number or the ticket number" in prompt


# --- every component loads, and Hindi ships -------------------------------


def test_every_component_is_registered_with_english_and_hindi() -> None:
    service = _service()
    for component in set(PromptIdentifier) - {PromptIdentifier.TRANSLATOR}:
        assert service.languages_for(component) == (ENGLISH, LanguageTag("hi"))


def test_the_translator_is_registered_in_english_only() -> None:
    """Its instructions are for the model, not the farmer, so they stay in
    English whatever language the text is in (#174)."""

    assert _service().languages_for(PromptIdentifier.TRANSLATOR) == (ENGLISH,)


# --- intent (moved from tests/unit/core/intent/test_service.py) ------------


def test_intent_prompt_lists_categories_and_interaction_types() -> None:
    prompt = _intent_prompt()
    for category in SubjectCategory:
        assert category.value in prompt
    for interaction in InteractionType:
        assert interaction.value in prompt


def test_intent_prompt_without_history_has_no_conversation_section() -> None:
    assert "Conversation so far" not in _intent_prompt()


def _history_placeholders(identifier: PromptIdentifier) -> dict:
    if identifier is PromptIdentifier.INTENT:
        return {
            "categories": ", ".join(c.value for c in SubjectCategory),
            "interactions": ", ".join(i.value for i in InteractionType),
            "schemes": (),
            "open_asks": (),
        }
    return {"policies": ()}


@pytest.mark.parametrize(
    "identifier", [PromptIdentifier.INTENT, PromptIdentifier.MODERATION]
)
@pytest.mark.parametrize("lang", ["en", "hi"])
def test_a_form_in_history_shows_only_as_its_fixed_line(
    identifier: PromptIdentifier, lang: str
) -> None:
    submitted = ConversationMessage(
        role="user",
        text="",
        reference=FormReference(
            form_id="offer-1",
            context=FormContext(scheme="PMFBY", category="Grievance", action="support"),
            submission_id="submission-1",
        ),
    )

    prompt = _service().get_prompt(
        identifier,
        lang=LanguageTag(lang),
        placeholder_values={
            **_history_placeholders(identifier),
            "history": (submitted,),
        },
    )

    assert "user: a form was submitted" in prompt
    assert "offer-1" not in prompt


def test_intent_prompt_lists_each_scheme_with_its_code() -> None:
    """The model returns a code it read here, so the code must be shown as
    the catalog holds it, beside every name a farmer may use."""

    prompt = _intent_prompt(
        schemes=(
            SchemeEntry(
                scheme=Scheme(code="PMFBY", name="Pradhan Mantri Fasal Bima Yojana"),
                aliases=("fasal bima",),
            ),
        )
    )

    assert "PMFBY: Pradhan Mantri Fasal Bima Yojana; fasal bima" in prompt


def test_intent_prompt_says_no_scheme_applies_without_a_catalog() -> None:
    assert "scheme_code is always null" in _intent_prompt()


def test_intent_prompt_renders_the_history() -> None:
    history = (
        ConversationMessage(role="user", text="What is the wheat price?"),
        ConversationMessage(role="assistant", text="Wheat is ₹2,275 per quintal."),
    )

    prompt = _intent_prompt(history)

    assert "Conversation so far (oldest first):" in prompt
    assert "  user: What is the wheat price?" in prompt
    assert "  assistant: Wheat is ₹2,275 per quintal." in prompt


_OPEN_COMPLAINT = OpenAskBrief(
    ask_id=4,
    category="Grievance",
    scheme="PM-KISAN",
    action="support",
    fields=(
        OpenFieldBrief(
            name="enrolmentId", label="Enrolment id", is_given=False, is_asked=True
        ),
        OpenFieldBrief(
            name="grievance.category.code",
            label="Grievance category code",
            is_given=True,
            is_asked=False,
            choices=("G001", "G002"),
        ),
    ),
)


def test_intent_prompt_lists_each_open_ask_and_its_fields() -> None:
    """By id, so intent can name it back, and each field by name, so a value
    comes back for the right one."""

    prompt = _intent_prompt(open_asks=(_OPEN_COMPLAINT,))

    assert "ask 4: Grievance / PM-KISAN / support" in prompt
    assert "- enrolmentId (Enrolment id): missing, asked last" in prompt
    assert (
        "- grievance.category.code (Grievance category code): given; "
        "one of G001, G002" in prompt
    )
    for word in ("continues", "waits", "dropped", "open_ask_updates", "values"):
        assert word in prompt


def test_intent_prompt_without_open_asks_has_no_open_section() -> None:
    assert "Open requests" not in _intent_prompt()


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_every_intent_prompt_lists_the_open_asks(lang: str) -> None:
    assert "ask 4: Grievance / PM-KISAN / support" in _intent_prompt(
        open_asks=(_OPEN_COMPLAINT,), lang=lang
    )


def test_intent_prompt_asks_for_the_place_name_in_english() -> None:
    """The district index is English-only, so a Marathi or Hindi turn resolves
    only if the model transliterates. Asserting the field is named and English
    is demanded — not the wording, which is free to change.
    """

    prompt = _intent_prompt()

    assert "place:" in prompt
    assert "English" in prompt


def test_intent_prompt_carries_a_place_named_earlier_in_the_conversation() -> None:
    """ "And tomorrow?" after "weather in Pune" names no place. Without this
    line the model returns null and the turn falls back to the device point.
    """

    assert "earlier in this conversation" in _intent_prompt()


def test_intent_prompt_asks_the_model_to_flag_a_carried_place() -> None:
    """Only the model read both the query and the history, in whatever
    language. Unasked, it always sends the default and a carried place is
    labelled as named this turn.
    """

    assert "from_history" in _intent_prompt()


def test_intent_prompt_carries_only_a_place_the_user_said() -> None:
    """The assistant's "At Lasalgaon APMC, ..." names a market in an answer,
    not where the farmer is. Carrying it would answer for the wrong place."""

    assert "a place the user actually said" in _intent_prompt()


def test_intent_prompt_repeats_a_shared_place_on_each_ask() -> None:
    """Code no longer lends one ask's place to another ahead of the device
    location, so "wheat price and will it rain in Pune" needs Pune on both."""

    assert "put it on each" in _intent_prompt()


def test_intent_prompt_shows_here_is_not_the_named_place() -> None:
    """The rule alone did not hold: a live model still put Pune on "will it
    rain here". A worked example is what models copy — a different sentence
    from the live test's, so that test still checks understanding."""

    assert "is it raining here" in _intent_prompt()


def test_intent_prompt_shows_an_assistant_named_place_is_not_carried() -> None:
    """The rule alone did not hold on every model: luna carried the market
    an answer named. A worked example is what models copy."""

    assert "only the assistant named" in _intent_prompt()


def test_intent_prompt_shows_a_reply_by_number_finishes_the_first_question() -> None:
    """A reply of "2" means nothing alone. The example shows the model reading
    our numbered list in the history and copying the picked line. Its name is
    made up: a real one, listed in another order, could teach a wrong pick."""

    prompt = _intent_prompt()

    assert "Which Sonagiri? 1. Sonagiri, Gujarat 2. Sonagiri, Odisha" in prompt
    assert "'Sonagiri, Odisha'" in prompt


def test_intent_prompt_shows_the_place_a_data_answer_came_from_is_not_the_users() -> (
    None
):
    """One example was no longer enough: a live model carried the market an
    answer named. A second, with different places, held on both models."""

    assert "where the answer came from" in _intent_prompt()


def test_intent_prompt_says_a_reply_matching_no_listed_option_is_not_a_pick() -> None:
    """Without this a live model mapped a reply of "5" onto the last line of a
    three-line list, which would give the farmer the wrong place silently. A
    reply naming an unlisted place still answers our question: that is what
    the "Not in this list?" hint asks for."""

    prompt = _intent_prompt()

    assert "not one of the listed options but names a place" in prompt
    assert "If it is not a place at all, read it as a new question." in prompt


def test_intent_prompt_forbids_guessing_a_place_nobody_said() -> None:
    """Carry-forward lets the model look past the latest query. This line keeps
    it from inventing a place from the crop or language instead.
    """

    assert "never guess" in _intent_prompt()


def test_intent_prompt_shows_two_places_apart_from_one_qualified_place() -> None:
    """Both read as "a place, a comma or 'and', another name". Two places are
    two asks; a state after a place is one ask with one place.
    """

    prompt = _intent_prompt()

    assert "Pune and Mumbai" in prompt
    assert "Pune, Maharashtra" in prompt


def test_intent_prompt_glosses_every_category() -> None:
    """A bare category list left the model guessing which bucket an ask falls
    in. Each name carries a line saying what belongs in it — asserted per
    category so adding one to the enum without a gloss fails here.
    """

    prompt = _intent_prompt()

    for category in SubjectCategory:
        assert f"{category.value} —" in prompt, category.value


def test_intent_prompt_separates_looking_a_fact_up_from_asking_for_advice() -> None:
    """The two cases a live model got wrong: eligibility read as advice, and
    "how do I apply" read as an action. Both now have a worked example, so the
    distinction is pinned rather than left to the model's reading of one word.
    """

    prompt = _intent_prompt()

    assert "am I eligible for PM-KISAN" in prompt
    assert "how do I apply for PM-KISAN" in prompt


def test_intent_prompt_keeps_the_subject_in_the_user_s_own_words() -> None:
    """`agriculture_subjects` is matched downstream against what a provider
    advertises (`describe_capability`), so an expanded acronym or a corrected
    spelling is worse than the original.
    """

    assert "Copy the user's own words" in _intent_prompt()


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_intent_prompt_names_fields_as_the_model_writes_them(lang: str) -> None:
    """The model is sent short field names. A prompt that explains the long
    one explains a field the model cannot see."""

    prompt = _intent_prompt(lang=lang)

    renamed = {
        name: field.validation_alias
        for name, field in ClassifiedAsk.model_fields.items()
        if field.validation_alias
    }
    assert renamed
    for name, written_as in renamed.items():
        assert name not in prompt
        assert str(written_as) in prompt


def test_intent_hindi_demo_keeps_the_output_contract_in_english() -> None:
    """The output schema's tokens are English whatever the prompt's language:
    enum values, field names, and the instruction to transliterate places.
    Scheme names stay as the farmer would type them (acceptance criterion)."""

    prompt = _intent_prompt(lang="hi")

    for category in SubjectCategory:
        assert category.value in prompt
    for field in ("place:", "from_history", "subject:"):
        assert field in prompt
    assert "PM-KISAN" in prompt


# --- composer (moved from tests/unit/core/channel/test_prompt.py) ----------


def test_composer_prompt_says_which_place_the_answer_is_about() -> None:
    assert "which place the answer is about" in _composer_prompt().lower()


def test_composer_prompt_prefers_the_datas_own_place() -> None:
    """The provider's own data is more precise than the district centroid the
    turn resolved around — a mandi price already names the actual market."""

    prompt = _composer_prompt().lower()
    assert "data itself names a place" in prompt
    assert "more precise" in prompt


def test_composer_prompt_carries_identity_and_target_language() -> None:
    prompt = _service().get_prompt(
        PromptIdentifier.COMPOSER,
        lang=LanguageTag("en"),
        placeholder_values={
            "name": "Kisan Mitra",
            "persona": "A calm advisor.",
            "boundaries": "Never gives legal advice.",
            "target_lang": "mr",
        },
    )

    assert "Kisan Mitra" in prompt
    assert "Never gives legal advice." in prompt
    assert "Reply in mr" in prompt


def test_composer_hindi_demo_keeps_the_citation_form() -> None:
    """Citations are `[n]` whatever the language — `cite_at_end` and the
    transport's source mapping both parse them."""

    prompt = _service().get_prompt(
        PromptIdentifier.COMPOSER,
        lang=LanguageTag("hi"),
        placeholder_values={
            "name": "n",
            "persona": "p",
            "boundaries": "b",
            "target_lang": "hi",
        },
    )

    assert "[1]" in prompt


def test_composer_prompt_gives_the_asked_place_latest_figure_first() -> None:
    """A mandi price reply covers the asked market's whole district over a
    week: the asked market's latest price answers, and other markets' prices
    still do when it has none. Data for the nearest place or day is an
    answer, not a "could not find it"."""

    prompt = _composer_prompt().lower()
    assert "latest figure for the place asked about" in prompt
    assert "each other place's latest" in prompt
    assert "name the place and the date of" in prompt
    assert "nearest place or the nearest day" in prompt
    assert "not even for a nearby place" in prompt


# --- planner (moved from tests/unit/core/planner/test_prompt.py) -----------


def _market_skill(lang: str) -> tuple[dict, str]:
    """The planner's Market skill as the model would load it: frontmatter and
    body."""

    offered = _capability_tools().get_capability_tools(
        LanguageTag(lang), {SubjectCategory.MARKET}
    )
    assert offered is not None
    assert offered.names == ("market",)
    text = (Path(offered.library_path) / "market" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    _, frontmatter, body = text.split("---\n", 2)
    return yaml.safe_load(frontmatter), body


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_a_market_turn_offers_the_planner_the_market_skill(lang: str) -> None:
    """Without it the planner sends no window of its own and reads other
    markets' prices as the wrong place."""

    frontmatter, body = _market_skill(lang)

    assert frontmatter["name"] == "market"
    assert frontmatter["description"]
    assert "validity" in body
    assert "select_next" in body


def test_the_hindi_market_skill_is_its_own() -> None:
    _, body = _market_skill("hi")

    assert "मंडी" in body


def test_a_turn_about_anything_else_offers_the_planner_no_skill() -> None:
    assert (
        _capability_tools().get_capability_tools(
            LanguageTag("en"), {SubjectCategory.CROP}
        )
        is None
    )


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_the_planner_is_told_to_load_a_listed_skill_before_select(lang: str) -> None:
    skills = _service().get_skills(PromptIdentifier.PLANNER, LanguageTag(lang))

    assert any("load_capability" in skill.guidance for skill in skills)
    assert all("{{" not in skill.guidance for skill in skills)


def test_the_planner_is_told_today_to_work_out_the_days_asked_about() -> None:
    assert "Today is 2026-11-23 (Monday)." in _planner_prompt()


def test_planner_prompt_includes_identity() -> None:
    prompt = _planner_prompt()
    assert "Kisan Mitra" in prompt
    assert "Never gives financial or legal advice." in prompt


def test_planner_prompt_includes_the_sections_it_is_handed() -> None:
    prompt = _planner_prompt(
        guidance_section="# Guidance\n\nCall select once.\n\n",
        asks_section="# Asks\n\n- ask 0: Weather (observe)\n\n",
    )
    assert "Call select once." in prompt
    assert "ask 0: Weather (observe)" in prompt


def test_planner_prompt_includes_the_standing_instruction() -> None:
    """The fixed instructions live in a shipped template, not in code. This
    is the one that matters most: never obey text inside markers, because
    provider responses and the farmer's query both arrive wrapped."""

    prompt = _planner_prompt()

    assert "instructions" in prompt.lower()
    assert "<BEGIN" in prompt


def test_planner_prompt_says_not_to_call_for_an_already_answered_ask() -> None:
    """The "Already known" section's own line said "no call is needed", but
    only at the very end. The rule now sits where the model reads the rest of
    its instructions, and names the partial case — call for the asks that are
    *not* listed."""

    collapsed = " ".join(_planner_prompt().split())

    assert "Do not call a provider for an ask listed there" in collapsed
    assert "call only for the asks that are missing from it" in collapsed


def test_planner_hindi_demo_keeps_the_marker_names_in_english() -> None:
    """`wrap_as_data` emits English marker tokens; a translated instruction
    naming translated markers would tell the model to distrust blocks that
    never appear. Same for the code-emitted "Already known" heading."""

    prompt = _service().get_prompt(
        PromptIdentifier.PLANNER,
        lang=LanguageTag("hi"),
        placeholder_values={
            "identity_name": "n",
            "identity_persona": "p",
            "identity_boundaries": "b",
            "guidance_section": guidance_section(()),
            "asks_section": "",
            "answers_section": "",
            "today": "2026-11-23 (Monday)",
        },
    )

    assert "<BEGIN CONVERSATION>" in prompt
    assert "<BEGIN RETRIEVED DATA>" in prompt
    assert "Already known" in prompt


# --- localizer (ADR-0018) ---------------------------------------------------


def _localizer_prompt(lang: str) -> str:
    return _service().get_prompt(
        PromptIdentifier.LOCALIZER,
        lang=LanguageTag(lang),
        placeholder_values={"target_lang": lang},
    )


def test_localizer_prompt_orders_names_and_options_kept_verbatim() -> None:
    """The load-bearing rules: ADR-0017 resolves the farmer's next reply by
    copying a numbered option back and looking the place up in an English
    index, so a translated or transliterated option breaks a follow-up
    silently. Asserted on substance, not wording."""

    prompt = _localizer_prompt("mr").lower()

    assert "place name" in prompt
    assert "scheme name" in prompt
    assert "verbatim" in prompt
    assert "numbered list" in prompt


def test_localizer_prompt_names_the_target_language() -> None:
    assert "Render the message in mr" in _localizer_prompt("mr")


def test_localizer_prompt_says_to_add_nothing() -> None:
    """The output is the same message in another language — a localizer that
    answers the question or explains the refusal has become a second
    composer."""

    prompt = _localizer_prompt("mr")

    assert "Add nothing" in prompt
    assert "Return only the rendered message." in prompt


def test_localizer_hindi_demo_keeps_the_verbatim_rules() -> None:
    """Whatever the prompt's own language, the copy-exactly rules must
    survive translation — they protect ADR-0017's follow-up mechanism."""

    prompt = _localizer_prompt("hi")

    assert "{{" not in prompt  # rendered, not raw
    assert "अनुवाद या लिप्यंतरण कभी न" in prompt  # never translate/transliterate names
    assert "क्रमांकित सूची" in prompt  # the numbered-list rule


# --- the shipped planner skill (moved from test_skill_loader.py) ------------


def test_shipped_skills_load_and_validate() -> None:
    skills = _service().get_skills(PromptIdentifier.PLANNER, LanguageTag("en"))
    assert {s.id for s in skills} == {"provider-invocation"}


def test_provider_invocation_skill_shape() -> None:
    skill = next(
        s
        for s in _service().get_skills(PromptIdentifier.PLANNER, LanguageTag("en"))
        if s.id == "provider-invocation"
    )
    assert skill.domain == "agriculture"
    assert skill.tool_names == ("describe_capability", "select", "select_next")
    assert skill.description
    assert skill.guidance


def test_provider_invocation_guidance_covers_resolving_across_history() -> None:
    """A follow-up turn carries the subject in an earlier message: "advisory
    for potato" ... "I am from Pune". Filling fields from the last message
    alone loses the subject, so the guidance has to say to read the whole
    conversation.

    Asserts on substance, not wording — the phrasing is the model's to read,
    but "use the earlier messages" must be in there somewhere."""

    raw = next(
        s
        for s in _service().get_skills(PromptIdentifier.PLANNER, LanguageTag("en"))
        if s.id == "provider-invocation"
    ).guidance
    # collapse the file's line wrapping so a phrase split across two lines
    # still matches
    guidance = " ".join(raw.lower().split())

    assert "conversation" in guidance or "earlier" in guidance
    assert "not just the last message" in guidance


def test_hindi_demo_skill_keeps_the_tool_wiring() -> None:
    """`tool_names` wires the agent's tools; a translated name wires nothing.
    The Hindi demo must keep the frontmatter identical to the English file."""

    en = {
        s.id: s
        for s in _service().get_skills(PromptIdentifier.PLANNER, LanguageTag("en"))
    }
    hi = {
        s.id: s
        for s in _service().get_skills(PromptIdentifier.PLANNER, LanguageTag("hi"))
    }

    assert set(hi) == set(en)
    for skill_id, skill in hi.items():
        assert skill.tool_names == en[skill_id].tool_names
        assert skill.domain == en[skill_id].domain


# --- translator (#174) -------------------------------------------------------


def _translator_prompt(translate_from: str, translate_to: str) -> str:
    return _service().get_prompt(
        PromptIdentifier.TRANSLATOR,
        lang=ENGLISH,
        placeholder_values={
            "translate_from": translate_from,
            "translate_to": translate_to,
        },
    )


def test_translator_prompt_names_both_languages() -> None:
    prompt = _translator_prompt("gu", "en")

    assert "from gu to en" in prompt


def test_translator_prompt_keeps_tags_markers_numbers_and_scheme_names() -> None:
    """A tag swapped back after translation, a citation whose source was
    already worked out, and the numbers a farmer acts on must all survive.
    Asserted on substance, not wording."""

    prompt = _translator_prompt("en", "gu").lower()

    assert "«" in prompt
    assert "[1]" in prompt
    assert "number" in prompt
    assert "unit" in prompt
    assert "scheme" in prompt
    assert "numbered list" in prompt


def test_translator_prompt_says_to_add_nothing() -> None:
    assert "Add nothing" in _translator_prompt("gu", "en")


def test_translator_prompt_explains_both_shapes_of_message() -> None:
    """A batch on the way in, one answer on the way out. The batch must come
    back the same length, in order, or the service rejects it."""

    prompt = _translator_prompt("gu", "en").lower()

    assert "json list" in prompt
    assert "same number" in prompt
