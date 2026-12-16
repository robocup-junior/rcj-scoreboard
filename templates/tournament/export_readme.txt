{% autoescape off %}# {{ tournament.name }} ({{ tournament.slug }})

Generated {{ generated }} in {{ tournament.timezone }}.
{% if archived %}Archived {{ archived }}.{% else %}The tournament was still editable when this copy was made.{% endif %}

Keep this ZIP private. It includes internal results, unpublished changes,
referee names, team hand-ins, reviews with reviewer names and the activity
history. A later change or deletion on the scoreboard cannot update a copy
you keep.

- Open the HTML files in standings/ in a browser to read or print the
  soccer and Rescue rankings offline. Each filename starts with the league
  abbreviation (or league ID for a nonstandard code) and ends in overall
  or the stage ID from tournament.json.
- teams.csv lists the teams in each league.
- reviewers.csv names each reviewer of a submitted review, as the review
  pages do: the full name, or the e-mail address when no name is set.
- documents/ holds the files and inline images teams handed in. Each
  submitted version in tournament.json lists its files by their path here.
- matches.csv lists soccer matches and their recorded scores.
- referee-assignments.csv uses the same match numbers as matches.csv.
- runs.csv lists runs and scores for tournaments with a Rescue league.
- audit.csv identifies each recorded action, actor ID and affected fields.
  It omits record descriptions and field values.
- tournament.json contains selected competition records keyed by model
  and primary key. Foreign keys are IDs. It includes each document's
  questions and rubric, every submitted version of a team's answers and
  every submitted review with its scores and comments. It omits drafts,
  reviews not yet submitted, account and contact details, private
  comments, other uploaded files and access tokens.

CSV files use UTF-8 and tournament time with UTC offsets. Standings
use the tournament scoring rules, including any goal difference cap.
This download is for reference. It cannot restore the database.
{% endautoescape %}
