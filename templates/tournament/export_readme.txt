{% autoescape off %}# {{ tournament.name }} ({{ tournament.slug }})

Generated {{ generated }} in {{ tournament.timezone }}.
{% if archived %}Archived {{ archived }}.{% else %}The tournament was still editable when this copy was made.{% endif %}

Keep this ZIP private. It includes internal results, unpublished changes,
referee names, team hand-ins, reviews and interview scores with judge
names and the activity history. A later change or deletion on the scoreboard cannot update a copy
you keep.
{% if missing %}
These handed-in files were missing from storage when this copy was made,
so the ZIP does not hold them:
{% for name in missing %}- {{ name }}
{% endfor %}{% endif %}

- Open the HTML files in standings/ in a browser to read or print the
  soccer and Rescue rankings offline. Each filename starts with the league
  abbreviation (or league ID for a nonstandard code) and ends in overall
  or the stage ID from tournament.json.
- teams.csv lists the teams in each league.
- reviewers.csv names each reviewer of a submitted review, as the review
  pages do: the full name, or the e-mail address when no name is set.
- interviewers.csv names each interviewer of a submitted interview score
  the same way.
- interview-results.csv lists each team's interview result as the Interviews
  tab of the Ranking page shows it: scores submitted and expected, points,
  maximum points and the result from 0 to 100.
- documents/ holds the files and inline images teams handed in. Each
  submitted version in tournament.json lists its files by their path here.
  Inline images in answers point to those files instead of the live site.
- matches.csv lists soccer matches and their recorded scores.
- referee-assignments.csv uses the same match numbers as matches.csv.
- runs.csv lists run numbers, codes and scores for tournaments with a Rescue league.
- audit.csv identifies each recorded action, actor ID and affected fields.
  It omits record descriptions and field values.
- tournament.json contains selected competition records keyed by model
  and primary key. Foreign keys are IDs. It includes each document's
  questions and rubric, every submitted version of a team's answers, every
  submitted review with its scores and comments, and each interview with
  its rubric and submitted scores and comments. A review or interview score
  marked as a conflict of interest has its conflict time and reason; a
  review whose reviewer was unassigned has its unassigned time, and an
  interview score whose interviewer is no longer assigned has unassigned
  set to true. Neither counts toward results. For a signed Rescue run it has
  the captain's answer and comment, not the signature. It omits drafts, scores and
  reviews not yet submitted, account and contact details, other uploaded
  files and access tokens.

CSV files use UTF-8 and tournament time with UTC offsets. Standings
use the tournament scoring rules, including any goal difference cap.
This download is for reference. It cannot restore the database.
{% endautoescape %}
