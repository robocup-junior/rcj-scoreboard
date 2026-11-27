# Ranking page per sport, and documents clean-up

Part of the documents port (#536). Decided with the user on 2026-11-17.

## Documents area

1. The Documents hub loses its **Ranking** tab. Its team × document table moves to the Ranking page's Documents tab, with its saved filter.
2. **Score type** (Absolute / Normalized) is removed from templates and documents. A document gives its rubric points; how they count is set on the Ranking page.
3. **Counts toward ranking** stays on templates and documents.
4. The **ranking weight %** leaves the document editor and the Documents hub; it is set on the Ranking page.
5. Team portal tabs: **Documents → Submissions**, **Files → Handouts**. The organizer area keeps the name Cabinet.

## Ranking page

6. One sidebar tool **Ranking** per sport (soccer, rescue; not OnStage), filtered by league like the other hubs. Committee and host only; nothing public. Read-only on an archived tournament.
7. Tabs: **Overall** · **Runs** (rescue) / **Matches** (soccer) · **Documents**.
8. **Rescue Overall:** per league, a weight per run stage (Main competition, Technical Challenge, …) and for Documents, in %, adding up to 100. Defaults: Main competition 80 %, Documents 20 %, Technical Challenge 0 %.
9. **Rescue Runs:** per stage, how runs count (best N runs; sum, or mean normalized per normalization group). Moves here from the stage settings. The four fixed CMS ranking modes are removed; ruling 8 and this replace them.
10. **Soccer:** the Award ranking tool becomes the soccer Ranking page (no second soccer ranking). **Overall** = the award total in points (gameplay Table 1 points + documents + interview 5, sportsmanship 3, community 5; hand-entered scores are entered here). **Matches** = gameplay place and Table 1 points; the Table 1 settings (30/27/25, then 28 − place) move here.
11. **Documents tab:** the table plus a per-league switch:
    - **Weighted** (default): each counting document as a percent of its rubric maximum, or of the league's best team when "Normalize to the best team" is on; weights per document add up to 100 % (equal by default).
    - **Sum of points:** the counting documents' rubric points are added up; no weights.
    In soccer the documents part enters Overall as points: Weighted scales to a maximum set on the tab; Sum adds the points.
12. A team with no runs or no scored documents gets 0 for that part and is marked **incomplete**.
13. Clean slate: nothing in production; settings live in new fields/tables in the initial migrations; existing tournaments start from the defaults.
14. **No public award page** (decided 2026-11-17): the public soccer award page, its Publish switch and the "Publish the awards" to-do are gone. The ranking is staff only; the final ranking of a league is still published by hand from the standings.
15. **Overall ranks:** a team that is incomplete or has a total of 0 gets no rank (shown "—", listed after the ranked teams by total, then name). Ranked teams share a rank only on a full tie after the tie-breakers: Rescue, per the rules, the higher run part (mean of the normalized scores of the counted Main competition runs), then the shorter total time of those runs; soccer, the better gameplay place.
16. **Interviews** (decided 2026-11-18, `2026-11-18-interviews-design.md`; amends 7, 8 and 10): both Ranking pages gain an **Interviews** tab (per league with an interview: each team's interviewers scored / expected, score / maximum, 0–100, and a link to the team's interview page). Rescue Overall gains an **Interviews** part (default 0 %) when the league's interview counts toward the ranking; a team with no interview score is incomplete when the part has a weight; the weights still add up to 100. When the interview stops counting while its stored weight is above 0, the part stays, shown as "not counting": 0 for every team and never incomplete, so the weights keep adding up to 100 and the host can move the weight. Soccer's interview score is computed from the league's interview (0–100 scaled to the interview maximum, default 5) when it counts toward the ranking; a score entered on Overall overrides it, clearing it returns to the computed one, and a team with neither is incomplete.
