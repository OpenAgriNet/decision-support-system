# #263 A: form fields become slots

Part of #263. Stacks on #192. Index: `263-text-journey.md`.

## Problem

A grievance ask's inputs (enrolment ID, category, description, the OTP) live
only in the form. Settlement knows action, scheme and place, not the call's
fields. A text-only client needs settlement to know which inputs are filled
and which to ask for, in what order.

## Where the fields come from

The **`ActionSchema`** in the form registry, read from the API packs at boot,
keyed by `FormContext(scheme, category, action)`. Known as soon as intent's
action and scheme are resolved.

Not the discovery response: discovery returns who serves the ask
(`ProviderCapability`), not the call's fields or rules. Fetching each
provider's schema per turn would change the network adapter, which the epic
rules out.

## One slot per `must_send` field, filled by its source

| `FieldSource` | Example path | Slot starts | Filled by |
|---|---|---|---|
| FIXED | `scheme.code` | `Resolved` (the schema's `const`) | Code, when the frame is built |
| PROVIDER | `provider.id`, `provider.descriptor.name` | `Resolved` from the discovered provider; none found → cannot serve | Code, from discovery (runs before settlement since #192) |
| FARMER | `grievance.category.code`, `grievance.description`, `enrolmentId` | `Missing`, unless the first message already gives it | Planner's `settle` tool (C): code first, then LLM |
| INIT | `challenge.response.value` (the OTP) | Not needed until init has run | Code (digits). Never stored (B) |

- The slot keeps the field's rules (pattern, length, options), so the text
  path checks a value exactly as the form path does.
- When every slot is resolved, the values go to `build_action_attributes`
  unchanged: filing is the same for a form and a text journey.

## The order the farmer is asked in

A fixed rule, in code, in the planner stage. The planner and composer follow
it; they do not choose it.

1. **Farmer fields init does not need**, e.g. category and description.
   Asked together first.
2. **Farmer fields init needs**, e.g. the enrolment ID. The fields of the
   scheme's init `ActionSchema`. Asked once group 1 is in.
3. **Init runs**, the OTP is sent.
4. **INIT fields**: the OTP (`challenge.response.value`).

A scheme with no init (PMFBY) has only group 1.

**First turn:** the planner fills every slot it can from the first message
(FIXED, PROVIDER, and any farmer value already given), so the farmer is only
asked for what is still open, in the order above.

Each slot records whether it was asked (`user_input_state`: pending, asked,
NA). The slots asked this turn are marked `asked`; B keeps that in Redis so
the next turn knows what the reply answers.

## Clients

- **Can show forms:** the form is sent as today. No field slots.
- **Can't show forms:** the composer asks for the next group, by the fields'
  labels. No form block.

## Steps

Each step: test first, then code, full suite green, review, one commit.

1. **A slot knows its source and rules** (tier 1, `core/settlement/`).
2. **Field slots from the `ActionSchema`** (tier 1). Once action and scheme
   are resolved, one slot per `must_send` field. FIXED resolved; FARMER
   missing; INIT not needed yet.
3. **PROVIDER slots from discovery** (tier 1 + tier 3 wiring). Resolved from
   the ask's discovered provider; none found → cannot serve.
4. **The asking order** (tier 1). A pure function: given the slots and the
   scheme's init schema, the next group to ask. Marks it `asked`.
5. **Text-only flag** (tier 2, HTTP mapping). `message.attributes.response.acceptsForms`,
   default `true` (today's behaviour). `false` → field slots are built and
   asked in text.
6. **Composer asks for the next group** (tier 3). No form block for a
   text-only client; the form as today otherwise.
7. **Docs.** `DSS_ARCHITECTURE.md` settlement paragraph; tech-stack line.

## Not in A

Keeping slots between turns (B). Reading a reply into a slot (C). Running
init and filing (D).
