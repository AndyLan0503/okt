---
kind: rule
title: The house style for every app's UI
summary: The look every app of the org shares (type, shapes, palette roles, controls, accessibility floors); read it before designing, building or reviewing any screen.
brief: <The org's type, shapes, palette roles and controls in a few lines.> Screens are scored by the rubric below.
inherit: on-demand
when: [ui, design, screen, mockup, house style, palette, font, typography, theme, accessibility, design review, rubric]
owners: ["@<owner>"]
review_by: <YYYY-MM-DD>
---
Every app of the org shares one look. A repo's UI doc names its palette and where these values live in its code.

## Type, shapes and color

<The typeface and its weights by role; corner radii; how surfaces are grouped; palette roles.>

## Accessibility floors

Text meets WCAG AA contrast, touch targets are at least 44 points, and every screen works at the largest text size.

## Scoring rubric

Score each screen from 0 to 4 on platform conformance, hierarchy and layout, this house style, words in every language, and states and accessibility. 0 is broken, 2 works with visible problems, 4 is what the org ships.
