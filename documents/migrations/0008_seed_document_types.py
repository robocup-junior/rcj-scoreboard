"""Seeds the site library (2026) from the old soccer catalogue and links existing documents.

The five site types are the values of the former ``soccer.materials`` catalogue and its 2026
rubric templates, copied here so those files can go. Every tournament with a document made from
one of them gets its own copy of that type and the document is linked to it (``Document.type``);
0009 then drops ``template_key``. Reverse: ``template_key`` is restored from the linked type and
the library is emptied.
"""

from django.db import migrations

from core.migration_audit import summary

YEAR = 2026

SITE_TYPES = [{'key': 'tdp',
  'name': 'Team description paper',
  'description': '',
  'hand_in': 'form',
  'formats': [],
  'max_file_mb': None,
  'blocks': [{'block_id': 'main',
              'title': 'Team description paper',
              'questions': [{'question_id': 'electrical',
                             'type': 'input',
                             'title': 'Electrical design',
                             'required': False},
                            {'question_id': 'mechanical',
                             'type': 'input',
                             'title': 'Mechanical design',
                             'required': False},
                            {'question_id': 'software',
                             'type': 'input',
                             'title': 'Software and strategy',
                             'required': False},
                            {'question_id': 'open_source',
                             'type': 'url',
                             'title': 'Link to your open-source repository (optional)',
                             'required': False}]}],
  'requirement': 'required',
  'counts_toward_ranking': True,
  'unscored': False,
  'scope': 'league',
  'rubric': [{'client_key': 'tdp-rubric',
              'title': 'TDP rubric',
              'weight': 1,
              'questions': [{'client_key': 'electrical',
                             'title': 'Electrical',
                             'description': 'Published rubric item (Technical Documentation '
                                            'Paper).',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Team did not submit on time. Little to no '
                                                        'original pictures, video, CAD renderings, '
                                                        'schematics, sketches, or work. Elements '
                                                        'of others’ work without proper '
                                                        'accreditation (e.g., non-referenced '
                                                        'previous team’s work).'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Documentation provides basic details of '
                                                        'electrical design. Includes some original '
                                                        'visual artifacts. May have minor '
                                                        'attribution issues or lack clarity.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Documentation provides sufficient detail '
                                                        'for a technical reader to replicate the '
                                                        'design process. Includes original visual '
                                                        'artifacts (e.g., wiring diagrams, '
                                                        'schematics, photos). Design appears '
                                                        'student-created.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Meets all Proficient criteria AND '
                                                        'evaluates use of resources (e.g., budget, '
                                                        'tools, components). Includes data-driven '
                                                        'reasoning for design decisions. Reflects '
                                                        'on failures and improvements. '
                                                        'Demonstrates growth in electrical '
                                                        'knowledge.'}],
                             'bonus': False},
                            {'client_key': 'mechanical',
                             'title': 'Mechanical',
                             'description': 'Published rubric item (Technical Documentation '
                                            'Paper).',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Documentation lacks a clear design '
                                                        'process or visuals. Contains minimal '
                                                        'mechanical diagrams or construction '
                                                        'steps. May include reused content without '
                                                        'context or credits.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Includes basic steps of mechanical '
                                                        'construction. Shows some original work '
                                                        '(e.g., CAD, prototypes). Describes how '
                                                        'components were built or assembled.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Clearly describes mechanical strategy and '
                                                        'design iterations. Visuals support the '
                                                        'narrative (e.g., annotated CAD, exploded '
                                                        'views). Includes testing data or notes on '
                                                        'how design was evaluated.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Meets all Proficient criteria AND '
                                                        'explains design trade-offs and '
                                                        'constraints (e.g., weight, materials, '
                                                        'mobility). Includes revisions based on '
                                                        'performance. Demonstrates a cohesive '
                                                        "mechanical strategy tied to the robot's "
                                                        'goals.'}],
                             'bonus': False},
                            {'client_key': 'software',
                             'title': 'Software',
                             'description': 'Published rubric item (Technical Documentation '
                                            'Paper).',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Software documentation is missing or '
                                                        'unclear. Code snippets are unoriginal, '
                                                        'unexplained, or lack context. No evidence '
                                                        'of debugging or iteration.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Some code is explained with comments or '
                                                        'screenshots. Includes a basic overview of '
                                                        'programming languages, libraries, or '
                                                        'platforms used.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Provides meaningful insight into code '
                                                        'structure and function. Describes '
                                                        'algorithmic logic and control schemes. '
                                                        'Includes some discussion of testing and '
                                                        'refinement.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Meets all Proficient criteria AND '
                                                        'includes version control usage, '
                                                        'flowcharts, or pseudocode. Reflects on '
                                                        'debugging, testing processes, and how '
                                                        'code evolved. Demonstrates thoughtful '
                                                        'programming choices tied to '
                                                        'performance.'}],
                             'bonus': False},
                            {'client_key': 'presentation',
                             'title': 'Presentation',
                             'description': 'Published rubric item (Technical Documentation '
                                            'Paper).',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Disorganized or incomplete documentation. '
                                                        'Poor formatting and navigation. No table '
                                                        'of contents or labeling of sections.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Document is readable and has a basic '
                                                        'structure. Sections are labeled, but may '
                                                        'lack clarity or polish. May be missing '
                                                        'timestamps or team member attributions.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Well-organized and easy to navigate. '
                                                        'Sections are clearly labeled and include '
                                                        'context (e.g., team roles, dates). Shows '
                                                        'collaboration across sub-teams.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Meets all Proficient criteria AND '
                                                        'includes a clear narrative of the team’s '
                                                        'journey. Demonstrates thoughtful '
                                                        'storytelling, aesthetics, and '
                                                        'professionalism. References all sources '
                                                        'and includes team reflections.'}],
                             'bonus': False},
                            {'client_key': 'bonus-hardware',
                             'title': 'Bonus: open-sourcing the CAD files, PCB and Schematic files',
                             'description': 'Bonus item; the rules give no level descriptors, only '
                                            'the sentence quoted on the Yes level.',
                             'scale_least': 0,
                             'scale_most': 1,
                             'required': True,
                             'levels': [{'label': 'No', 'points': 0},
                                        {'label': 'Yes',
                                         'points': 1,
                                         'description': '1 bonus point for Open-Sourcing the CAD '
                                                        'files, PCB and Schematic files.'}],
                             'bonus': True},
                            {'client_key': 'bonus-software',
                             'title': 'Bonus: open-sourcing software repositories',
                             'description': 'Bonus item; the rules give no level descriptors, only '
                                            'the sentence quoted on the Yes level.',
                             'scale_least': 0,
                             'scale_most': 1,
                             'required': True,
                             'levels': [{'label': 'No', 'points': 0},
                                        {'label': 'Yes',
                                         'points': 1,
                                         'description': '1 bonus point for Open-Sourcing Software '
                                                        'repositories.'}],
                             'bonus': True}]}],
  'scoring': {'max_points': 7, 'bonus_points': 2, 'levels': [0, 1, 3, 5]}},
 {'key': 'poster',
  'name': 'Poster',
  'description': '',
  'hand_in': 'file',
  'formats': ['pdf', 'png', 'jpg'],
  'max_file_mb': 20,
  'blocks': [{'block_id': 'main',
              'title': 'Poster',
              'questions': [{'question_id': 'file',
                             'type': 'file',
                             'title': 'Poster (file)',
                             'required': False}]}],
  'requirement': 'required',
  'counts_toward_ranking': True,
  'unscored': False,
  'scope': 'league',
  'rubric': [{'client_key': 'poster-rubric',
              'title': 'Poster rubric',
              'weight': 1,
              'questions': [{'client_key': 'abstract',
                             'title': 'Abstract',
                             'description': 'Poster Requirements: Abstract - A concise summary of '
                                            'the entire project. The abstract should summarize the '
                                            'critical elements of the poster, but should avoid '
                                            'repeating what is stated elsewhere in the poster.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Abstract is missing, unclear or wholy '
                                                        'incomplete (i.e omits many critical '
                                                        'elements of the poster).'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Abstract is somewhat incomplete (i.e. '
                                                        'omits some critical aspects of the '
                                                        'poster) OR repeats detailed information '
                                                        'already in the poster.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Abstract clearly summarizes each critical '
                                                        'component AND uses appropriate scientific '
                                                        'language.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Rubric 3 is satisfied AND there is a '
                                                        'clear intent to share actionable '
                                                        'knowledge.'}],
                             'bonus': False},
                            {'client_key': 'method-production-design',
                             'title': 'Method, Production & Design',
                             'description': 'Poster Requirements: Method / Robot Production / '
                                            'Design - A description of the choices made during the '
                                            "robots' production, including the rationale "
                                            'underlying those choices. Production includes the '
                                            'design, construction, programming, component '
                                            'selection, and overall process. Teams should indicate '
                                            'the programming language, sensors used, time and cost '
                                            'of development. Also to include a bill of materials '
                                            'for the major components.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Very little to no information about '
                                                        'production (i.e. design, construction, '
                                                        'programming, component selection, and '
                                                        'overall process).'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Some information about production (i.e. '
                                                        'those listed in rubric 1) OR complete '
                                                        'information is supplied but descriptions '
                                                        'are not clear and concise.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Complete information about production AND '
                                                        'the information is clear and concise.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Rubric 3 is satisfied AND there is a '
                                                        'clear intent to share all actionable '
                                                        'knowledge.'}],
                             'bonus': False},
                            {'client_key': 'data-results-discussion',
                             'title': 'Data, Results & Discussion',
                             'description': 'Poster Requirements: Data / Results / Discussion - '
                                            "The poster has details of the team's development and "
                                            'testing of the robot including any relevant data and '
                                            "modifications made as part of the robot's creation.",
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'No data is displayed OR data analysis is '
                                                        'not relevant to project development.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Minor data resulting from testing is '
                                                        'displayed OR significant data resulting '
                                                        'from testing is displayed but no major '
                                                        'modifications based upon the testing are '
                                                        'mentioned.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Significant data resulting from testing '
                                                        'is displayed AND major modifications were '
                                                        'made on the robot as a result of testing '
                                                        'AND data and results are displayed '
                                                        'clearly (e.g. using graphs or tables).'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Rubric 3 is satisfied AND the poster '
                                                        'demonstrates a clear understanding of the '
                                                        'link between testing, evaluation and '
                                                        'modification based upon the testing AND '
                                                        'method of testing is described so it may '
                                                        'be repeated by others.'}],
                             'bonus': False},
                            {'client_key': 'photos-graphics',
                             'title': 'Photos & Graphics',
                             'description': 'Poster Requirements: Photos / Images - All images, '
                                            'including graphics for styling, should either be '
                                            'original or available for non-commercial reuse with '
                                            'modification as per the creative commons license. Any '
                                            'photo or image should be labeled and cited especially '
                                            'if not original.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Several photos and graphics of a poor '
                                                        'quality OR are not relevant to the '
                                                        'related section of the poster.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Photos and graphics are relevant to the '
                                                        'related section of the poster but some '
                                                        'are not labeled or cited.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Photos and graphics are relevant AND '
                                                        'excellent quality AND appropriately '
                                                        'labeled and cited.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Rubric 3 is satisfied AND the amount of '
                                                        'images are appropriate to the content '
                                                        'being presented.'}],
                             'bonus': False},
                            {'client_key': 'layout-design',
                             'title': 'Layout & Design',
                             'description': 'Published rubric item.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'The poster does not follow a logical '
                                                        'layout OR contains many spelling or '
                                                        'grammatical errors.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'The poster follows a somewhat, but not '
                                                        'wholly, logical layout OR the poster '
                                                        'contains a few spelling or grammatical '
                                                        'errors.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'The poster has a clear and logical layout '
                                                        '(i.e. Information is easy to access for '
                                                        'the viewer, with graphics, images and '
                                                        'text appropriately positioned and font '
                                                        'size consistent). Spelling and grammar '
                                                        'are error free.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Rubric 3 under “Layout/ Design” AND has '
                                                        'an original design that effectively '
                                                        'highlights the team’s creativity and '
                                                        'professionalism.'}],
                             'bonus': False},
                            {'client_key': 'presentation',
                             'title': 'Presentation',
                             'description': 'Judged at the poster session.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'Team not present during poster '
                                                        'presentation session. Poster is outside '
                                                        'the format specifications.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'Team was absent for a significant portion '
                                                        'of the poster session OR was not able to '
                                                        'answer any questions adequately.'},
                                        {'label': 'Proficient',
                                         'points': 3,
                                         'description': 'Team was present during the poster '
                                                        'session but was regularly absent OR did '
                                                        'not actively engage OR did not adequately '
                                                        'answer questions.'},
                                        {'label': 'Excellent',
                                         'points': 5,
                                         'description': 'Team present during the entire poster '
                                                        'session AND actively engaged with judges, '
                                                        'participants, and guests AND did their '
                                                        'best to answer any/all questions.'}],
                             'bonus': False}]}],
  'scoring': {'max_points': 5, 'bonus_points': 0, 'levels': [0, 1, 3, 5]}},
 {'key': 'video',
  'name': 'Short-form video',
  'description': '',
  'hand_in': 'link',
  'formats': [],
  'max_file_mb': None,
  'blocks': [{'block_id': 'main',
              'title': 'Short-form video',
              'questions': [{'question_id': 'link',
                             'type': 'url',
                             'title': 'Link to your short-form video',
                             'required': False}]}],
  'requirement': 'optional',
  'counts_toward_ranking': True,
  'unscored': False,
  'scope': 'league',
  'rubric': [{'client_key': 'video-rubric',
              'title': 'Video rubric',
              'weight': 1,
              'questions': [{'client_key': 'video',
                             'title': 'Short Form Video TDP',
                             'description': 'A video shorter than 3 minutes about the feature the '
                                            'team is most proud of.',
                             'scale_least': 0,
                             'scale_most': 1,
                             'required': True,
                             'levels': [{'label': 'Developing',
                                         'points': 0,
                                         'description': 'The explanation is not easy to follow and '
                                                        'other teams cannot figure out what has '
                                                        'gone into this feature inside the robot.'},
                                        {'label': 'Satisfactory',
                                         'points': 1,
                                         'description': 'The video is easy to follow and a fellow '
                                                        'competitor can understand how this '
                                                        'feature has been done and why it can be '
                                                        'impactful in the robot.'}],
                             'bonus': False}]}],
  'scoring': {'max_points': 1, 'bonus_points': 0, 'levels': [0, 1]}},
 {'key': 'journal',
  'name': 'Engineering journal',
  'description': '',
  'hand_in': 'file',
  'formats': ['pdf'],
  'max_file_mb': 20,
  'blocks': [{'block_id': 'main',
              'title': 'Engineering journal',
              'questions': [{'question_id': 'file',
                             'type': 'file',
                             'title': 'Engineering journal (file)',
                             'required': False}]}],
  'requirement': 'optional',
  'counts_toward_ranking': False,
  'unscored': True,
  'scope': 'league',
  'rubric': [{'client_key': 'journal-rubric',
              'title': 'Journal review',
              'weight': 1,
              'questions': [{'client_key': 'process',
                             'title': 'Development process',
                             'description': 'TODO: confirm with committee. The 2026 Soccer rules '
                                            'publish no engineering journal rubric; this item is a '
                                            'placeholder.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing', 'points': 0},
                                        {'label': 'Satisfactory', 'points': 1},
                                        {'label': 'Proficient', 'points': 3},
                                        {'label': 'Excellent', 'points': 5}],
                             'bonus': False},
                            {'client_key': 'documentation',
                             'title': 'Documentation quality',
                             'description': 'TODO: confirm with committee. The 2026 Soccer rules '
                                            'publish no engineering journal rubric; this item is a '
                                            'placeholder.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing', 'points': 0},
                                        {'label': 'Satisfactory', 'points': 1},
                                        {'label': 'Proficient', 'points': 3},
                                        {'label': 'Excellent', 'points': 5}],
                             'bonus': False},
                            {'client_key': 'reflection',
                             'title': 'Testing and reflection',
                             'description': 'TODO: confirm with committee. The 2026 Soccer rules '
                                            'publish no engineering journal rubric; this item is a '
                                            'placeholder.',
                             'scale_least': 0,
                             'scale_most': 5,
                             'required': True,
                             'levels': [{'label': 'Developing', 'points': 0},
                                        {'label': 'Satisfactory', 'points': 1},
                                        {'label': 'Proficient', 'points': 3},
                                        {'label': 'Excellent', 'points': 5}],
                             'bonus': False}]}],
  'scoring': {'max_points': 0, 'bonus_points': 0, 'levels': [0, 1, 3, 5]}},
 {'key': 'community_award',
  'name': 'Community award vote',
  'description': '<p>Vote for the team that helped others most this weekend.</p>',
  'hand_in': 'form',
  'formats': [],
  'max_file_mb': None,
  'blocks': [{'block_id': 'vote',
              'title': 'Community award vote',
              'questions': [{'question_id': 'team',
                             'type': 'choice',
                             'title': 'Which team deserves the community award?',
                             'required': True,
                             'options': [],
                             'max_choices': 1,
                             'exclude_own_team': True},
                            {'question_id': 'why',
                             'type': 'input',
                             'title': 'Why?',
                             'required': False}]}],
  'requirement': 'optional',
  'counts_toward_ranking': False,
  'unscored': True,
  'scope': 'everyone',
  'rubric': [],
  'scoring': {}}]

COPIED = (
    "description",
    "hand_in",
    "formats",
    "max_file_mb",
    "blocks",
    "requirement",
    "counts_toward_ranking",
    "unscored",
    "scope",
    "rubric",
    "scoring",
)


def seed_site_types(apps):
    """The five site types, created when missing; ``{key: DocumentType}``."""
    DocumentType = apps.get_model("documents", "DocumentType")
    site = {}
    for spec in SITE_TYPES:
        site[spec["key"]], _ = DocumentType.objects.get_or_create(
            tournament=None,
            name=spec["name"],
            year=YEAR,
            defaults={
                **{field: spec[field] for field in COPIED},
                "sport": "soccer",
                "score_mode": "absolute",
                "late_policy": "accept_late",
            },
        )
    return site


def seed_and_link(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    DocumentType = apps.get_model("documents", "DocumentType")
    site = seed_site_types(apps)
    linked = {}
    for key, source in site.items():
        for tournament_id in (
            Document.objects.filter(template_key=key)
            .values_list("tournament_id", flat=True)
            .distinct()
        ):
            copy = DocumentType.objects.create(
                tournament_id=tournament_id,
                source=source,
                name=source.name,
                year=YEAR,
                sport=source.sport,
                score_mode=source.score_mode,
                late_policy=source.late_policy,
                **{field: getattr(source, field) for field in COPIED},
            )
            count = Document.objects.filter(tournament_id=tournament_id, template_key=key).update(
                type=copy
            )
            linked.setdefault(tournament_id, []).append(f"{source.name} ({count})")

    for tournament_id, parts in sorted(linked.items()):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"document types": ["templates", ", ".join(parts)]},
            note=(
                "Documents made from a template are linked to a copy of that document type "
                "in this tournament's type library."
            ),
            migration="documents.0008_seed_document_types",
        )


def restore_template_keys(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    DocumentType = apps.get_model("documents", "DocumentType")
    key_of = {spec["name"]: spec["key"] for spec in SITE_TYPES}
    for row in Document.objects.filter(type__isnull=False).select_related("type"):
        key = key_of.get(row.type.name)
        if key:
            Document.objects.filter(pk=row.pk).update(template_key=key)
    Document.objects.update(type=None)
    DocumentType.objects.update(source=None)
    DocumentType.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("documents", "0007_document_types")]

    operations = [migrations.RunPython(seed_and_link, restore_template_keys)]
