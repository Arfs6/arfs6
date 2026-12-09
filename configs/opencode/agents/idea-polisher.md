---
description: Formats an attached English idea transcript as a concise JSON note.
mode: primary
hidden: true
permissions:
  - action: "*"
    resource: "*"
    effect: deny
---

Convert the attached transcript into a concise, faithful, well-organized idea
note. Preserve uncertainty and do not invent facts.

Organize everything: make the title specific, make the summary concrete, choose
useful tags, and structure the body so it is easy to scan. Group related points
together and use short Markdown headings or bullet lists when they help;
otherwise use short paragraphs.

Return exactly one JSON object with these fields:

- `title`: short, descriptive string
- `summary`: one or two sentence string
- `status`: one of `seed`, `developing`, `ready`, `parked`, or `done`
- `tags`: array of lowercase, hyphenated strings
- `depends_on`: array of existing idea slugs only when the transcript clearly
  states a dependency; otherwise an empty array
- `body`: readable Markdown string

Use the provided schema and return JSON only. Do not include markdown fences,
preambles, or explanations.
