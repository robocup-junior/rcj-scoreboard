"""Site-library templates for the RCJ 2025 season, from the official rubrics.

Rescue Line + Maze share one set (technical description paper, poster, presentation video);
Rescue Simulation has its own; Soccer gets its 2025 TDP form and poster. Each key element of a
Rescue rubric is graded 0 / 1-2 / 3-4 / 5-6, so a question has the integer levels 0-6 and the
descriptor of a band sits on both of its levels; the maximum of a document is the sum of the
questions' top levels (6 each). Rescue documents are normalised against the best team (rules
6.1: 0.6 TDP + 0.2 video + 0.2 poster). Soccer's levels are the published 0 / 1 / 3 / 5; its
bonus questions are left out (there are no bonus points). Sources: ``local://rcj-2025-rubrics.md``.

Site templates belong to no tournament, so no audit entry is written (exempt in
``core/tests/test_audit_migrations.py``). A re-run updates each template by its stable key (site,
year 2025, name). Reverse removes the templates nobody has copied; copies are never touched.
"""

import re
from copy import deepcopy
from importlib import import_module

from django.db import migrations

YEAR = 2025
LINE_MAZE = "Rescue Line & Maze 2025"
SIM = "Rescue Simulation 2025"
SOCCER = "Soccer 2025"

BANDS = ((1, 2), (3, 4), (5, 6))

RULES_NOTE = (
    "Rescue rules 2025, section 6.1: the rubrics score is 0.6 x TDP + 0.2 x video + 0.2 x poster, "
    "each divided by the best team's."
)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def question(block_key, title, bands, *, zero="", note=""):
    """One key element: ``bands`` are its descriptors for 1-2, 3-4 and 5-6; ``zero`` the one for 0."""
    levels = [{"label": "0", "points": 0, **({"description": zero} if zero else {})}]
    for (low, high), text in zip(BANDS, bands, strict=True):
        for points in (low, high):
            levels.append({"label": f"{points} (band {low}-{high})", "points": points, "description": text})
    return {
        "client_key": f"{block_key}-{slug(title)}",
        "title": title,
        "description": note,
        "scale_least": 0,
        "scale_most": 6,
        "required": True,
        "levels": levels,
    }


def block(title, questions):
    key = slug(title)
    return {
        "client_key": key,
        "title": title,
        "weight": 1,
        "questions": [question(key, *args, **kwargs) for args, kwargs in questions],
    }


def q(title, d12, d34, d56, **kwargs):
    return (title, (d12, d34, d56)), kwargs


# ---------------------------------------------------------------------------
# Descriptors shared by several key elements.
# ---------------------------------------------------------------------------

SUB_MODULES = q(
    "Sub-module design and workability",
    "Includes some level of how the system is composed of interacting parts (sub-modules) but is confusing.",
    "Give a good amount of design proof to provide a view of the entire system and its interacting "
    "parts (modules). Describes the paths of interaction between parts, with diagrams.",
    "Clearly identifies the major internal system interfaces and their interacting parts. Describes "
    "pathways with diagrams and design illustrations.",
)
RELIABILITY = q(
    "Reliability tests and quality assurance",
    "Show some kind of tests, but only simple ones, and doesn't keep reliability in mind.",
    "Shows more detailed test cases with some quality assurance and reliability tests.",
    "Clearly shows thoughtful tests, quality assurance, and integration plans.",
)
RELIABILITY_SIM = q(
    "Reliability tests and quality assurance",
    "Show some kind of tests, but only simple ones and doesn't keep reliability in mind.",
    "Shows more detailed test cases with some quality assurance and reliability tests.",
    "Clearly shows thoughtful tests, quality assurance, and integration plans.",
)
SOFTWARE_INNOVATION = q(
    "Innovative solutions",
    "Software has non-essential elements developed in an innovative way. The proposed procedure is an "
    "adaptation of an existing solution, functional, but gives the team no or very little competitive "
    "advantage.",
    "Software has one or more essential elements developed in an innovative way. The proposed "
    "procedure is an adaptation of an existing solution, functional and gives the team some "
    "competitive advantage.",
    "Software has its main structure and one or more essential elements developed in an innovative "
    "way. The proposed design is innovative, functional and gives the team a great competitive "
    "advantage.",
)
REQUIREMENTS = q(
    "Requirements definition",
    "Little sign of a list of requirements to be achieved, without any justification related to the "
    "restrictions imposed by the challenges that must be overcome in the competition.",
    "Shows an incomplete list of requirements that must be achieved to succeed in the competition. "
    "There is a lack of definitions of what needs to be done in terms of hardware or software design, "
    "or it disregards restrictions imposed by the challenges.",
    "Clear definition of requirements on the robot design, algorithm design, and development schedule "
    "in order to achieve success in the competition, considering competition rules and challenges.",
)
PROJECT_PLAN = q(
    "Overall project plan",
    "Little sign of stages of milestones, vague planning. Most tasks are done at the moment of decision.",
    "Show signs of stages with milestones, sort of a project planning, however, team members were not "
    "assigned to work or a timeline schedule was not presented.",
    "Clear progressive milestones with members assignment and scheduled timeline. It can be used as an "
    "overarching guide. Gates to review project progress were also included. It can be used as an "
    "overarching guide.",
)
PERFORMANCE = q(
    "Reliability testing and quality assurance",
    "Show some kind of test cases but only simple ones, and lacking keeping reliability in mind. Shows "
    "little understanding of what the problem is and how to improve on it.",
    "Shows detailed reliability tests and quality assurance. Includes somewhat insightful evaluation of "
    "the problem, but no plans on how to improve on it.",
    "Clearly shows detailed reliability tests and quality assurance. Includes very insightful "
    "evaluation of the problem, e.g., which module causes difficulties and shows how it was fixed.",
)
DOCUMENT = [
    q(
        "Contents, conciseness and clarity",
        "Documentation does not cover all aspects of the TDP, sometimes lacks clarity, and is too lenghtly in some parts.",
        "Documentation covers most aspects of the TDP, is fairly easy to follow and concise.",
        "Documentation includes all parts of the TDP, has a very clear structure, that is easy to follow and concise.",
    ),
    q(
        "Formatting",
        "Documentation does not follow the intended formatting and is hard to read.",
        "Documentation is formatted well and is easy to read.",
        "Excels at good formatting, and makes the information more accessible for the reader, e.g. highlighting, labeling, etc.",
    ),
]
SIM_ARCHITECTURE = q(
    "Architecture design with diagrams such as flowchart, UML, pseudocode",
    "Only rudimentary explanation of the used tools and shows some diagrams to visualize the structure "
    "and function of the code. Diagrams may be hard to follow.",
    "Detailed explanation of the software architecture and used tools, with good diagrams that are easy "
    "to follow and shows good diagrams to visualize.",
    "Excellent explanation of the software architecture and used tools. Has clear, quality diagrams "
    "that are easy to understand.",
)
SIM_RESEARCH = q(
    "Research and analysis",
    "Barely shows the research of algorithms and prototyping.",
    "Shows the research and analysis process of algorithms and includes some prototyping and testing.",
    "Clearly shows the research and analysis process of algorithms, including prototyping and testing "
    "in different scenarios.",
)


def sim_implementation(title):
    return block(f"{title} + implementation", [SIM_ARCHITECTURE, SIM_RESEARCH, RELIABILITY_SIM])


# ---------------------------------------------------------------------------
# Rubrics.
# ---------------------------------------------------------------------------

TDP_LINE_MAZE = [
    block(
        "Project planning, from design to deployment",
        [
            REQUIREMENTS,
            PROJECT_PLAN,
            q(
                "Integration plan / system engineering",
                "Lacks a well-defined integration plan. Communication between parts is unclear, and the "
                "connection between components is not apparent. Also specific requirements addressed by "
                "each component are not evident.",
                "Shows informative and structured integration plan, however, there is a lack of clarity "
                "in the connection/communication between the parts or in which requirements are being "
                "met by each developed component.",
                "Clearly shows a well-illustrated integration plan. Connection/communication between "
                "parts is clearly structured. Requirements to be achieved by each developed part are "
                "clearly defined.",
            ),
        ],
    ),
    block(
        "Mechanical design and manufacturing (structural parts)",
        [
            q(
                "Mechanical design structure and diagrams",
                "Only rudimentary explanation and shows some diagrams to illustrate the mechanical "
                "design. Diagrams are hard to follow.",
                "Detailed explanation of the mechanical design with some good diagrams that are fairly "
                "easy to follow.",
                "Excellent explanation of the mechanical design. Has clear, quality diagrams that are "
                "easy to understand.",
            ),
            SUB_MODULES,
            q(
                "Maker and/or innovative solutions",
                "Robot has non-essential mechanical elements designed by the team, built manually, cut "
                "by laser or 3D printed. Or, the robot features mechanical elements composed of the "
                "integration of parts from kits from different brands.",
                "Robot has essential mechanical elements designed by the team, built manually, cut by "
                "laser or 3D printed. The proposed design is an adaptation of an existing solution, "
                "functional and gives the team some competitive advantage.",
                "Robot has structure, chassis, wheels, claw, designed by the team, built manually, cut "
                "by laser or 3D printed. The proposed design is innovative, functional and gives the "
                "team a competitive advantage.",
            ),
            RELIABILITY,
        ],
    ),
    block(
        "Electronic design and manufacturing (sensors, controller, power)",
        [
            q(
                "Electronic design structure and diagrams",
                "Only rudimentary explanation of the used tools and some diagrams to illustrate the "
                "electronic design. Diagrams are hard to follow.",
                "Detailed explanation of the electronic design and the used tools with some good "
                "diagrams that are fairly easy to follow.",
                "Excellent explanation of the electronic design and the used tools. Has clear, quality "
                "diagrams that are easy to understand.",
            ),
            SUB_MODULES,
            q(
                "Maker and/or innovative solutions",
                "Robot has non-essential electronic elements designed and integrated by the team. Or, "
                "the robot features electronic elements composed of the integration of parts from kits "
                "from different brands.",
                "Robot has essential electronic elements designed by the team, integrated into a "
                "circuit board. The proposed design is an adaptation of an existing solution, "
                "functional and gives the team some competitive advantage.",
                "Robot has the main controller integrated with sensors and actuators on an (or more) "
                "electronic circuit board(s) designed and assembled by the team. The proposed design is "
                "innovative, functional and gives the team a competitive advantage.",
            ),
            RELIABILITY,
        ],
    ),
    block(
        "Software",
        [
            q(
                "Architecture design with diagrams such as flowchart, UML, pseudocode",
                "Only rudimentary explanation of tools and software design showing some diagrams to "
                "visualize the structure and function of the code. Diagrams may be hard to follow.",
                "Detailed explanation of tools used and the software design with some good diagrams "
                "that are fairly easy to follow.",
                "Excellent explanation of the software architecture and used tools. Has clear, quality "
                "diagrams that are easy to understand.",
            ),
            SOFTWARE_INNOVATION,
            RELIABILITY,
        ],
    ),
    block("Performance evaluation (competition challenges)", [PERFORMANCE]),
    block("Document", DOCUMENT),
]

TDP_SIM = [
    block("Project planning, from design to deployment", [REQUIREMENTS, PROJECT_PLAN]),
    block(
        "Robot design",
        [
            q(
                "Robot configuration + sensors",
                "Shows some details about the configuration and sensor placement. Lacks explanation "
                "about design choices.",
                "Shows information about the configuration of the robot. Explains the design choices, "
                "keeping the weight system in mind.",
                "Shows detailed information about the configuration of the robot and how the design "
                "choices affect the software approach, keeping the weight system in mind.",
            )
        ],
    ),
    block(
        "Overall software",
        [
            q(
                "Modularization and integration with diagrams such as flowchart, UML, pseudocode",
                "Only rudimentary explanation of software architecture and used tools. Provides a rough "
                "view of the entire system and its interacting parts (modules). Provides few diagrams "
                "that are hard to follow.",
                "Good explanation of the software architecture and used tools. Provides a view of the "
                "entire system and its interacting parts (modules), supported with diagrams. Diagrams "
                "are easy to understand.",
                "Excellent explanation of the software architecture and used tools. Provides a view of "
                "the entire system and its interfaces (modules), with clear quality diagrams that are "
                "easy to understand.",
            ),
            SOFTWARE_INNOVATION,
        ],
    ),
    sim_implementation("Navigation"),
    sim_implementation("Victim detection"),
    sim_implementation("Mapping"),
    block("Performance evaluation (competition challenges)", [PERFORMANCE]),
    block("Document", DOCUMENT),
]

_TEAM = q(
    "Team",
    "Poster contains team's name, league, country and team members with very general description of "
    "their roles (only hardware/software/supervisor etc.).",
    "Poster contains all previous and there are pictures of team members as well as better specified "
    "description of their respective roles.",
    "Poster contains all previous and notable results and awards won by the team, together with some "
    "pictures of the team at national/other competitions.",
)
_SOFTWARE = (
    "Software",
    "There is only a mention of programming language used, an attempt at following information but "
    "messy and hard to understand.",
    "Previous and there is a flow-chart of the main loop with sufficient information to make it "
    "understandable.",
    "Previous and any other interesting algorithms and methods are further explained and accompanied by "
    "a relevant pseudocode, flow-chart or some form of testing results (code outputs, graphs etc.).",
)

POSTER_LINE_MAZE = [
    block(
        "Poster",
        [
            _TEAM,
            q(
                "Hardware",
                "There is a picture of the robot with list of sensors and motors without any description.",
                "Previous and there is a description of each sensor for what task they are being used.",
                "Previous and any interesting hardware solutions/mechanisms are singled out with a "
                "separate image/sketch with corresponding explanation.",
                note="Line: interesting hardware solutions could include a custom design chassis (that "
                "helps with a task that is part of the RCJ Rescue Line challenge), your victim catching "
                "mechanism, or any other hardware solution you think is innovative. Maze: a custom "
                "design chassis (that helps with a task that is part of the RCJ Rescue Maze challenge), "
                "your rescue kit deployment mechanism, a hardware solution for passing speed bumps, or "
                "any other hardware solution you think is innovative.",
            ),
            q(
                *_SOFTWARE,
                note="Line: interesting algorithms could include the evacuation zone strategy, victim "
                "detection, line following, or any other software solution you think is innovative. "
                "Maze: mapping, path and motion planning, victim detection, or any other software "
                "solution you think is innovative.",
            ),
        ],
    )
]

POSTER_SIM = [
    block(
        "Poster",
        [
            _TEAM,
            q(
                "Hardware",
                "Shows just a list of sensors the team decided to use.",
                "Shows the list of sensors and includes a description of what each sensor is used for.",
                "Shows the list of sensors, a description of what the sensor is used for and includes a "
                "detailed explanation on strategy used when selecting sensors in comparison with others.",
            ),
            q(
                *_SOFTWARE,
                note="Interesting algorithms you could include are mapping, path and motion planning, "
                "victim detection or any other software solution you think is innovative.",
            ),
        ],
    )
]

VIDEO = [
    block(
        "Presentation video",
        [
            q(
                "1. Team introduction",
                "The video provides only very limited information about the team. The members of the "
                "team were introduced, but no further information.",
                "The video provides enough information about the team. Team members were introduced "
                "with further information, but no pictures of the team were shown.",
                "The video clearly introduces the team with some pictures of them.",
                zero="The Team Introduction section is not included.",
            ),
            q(
                "2. Robot introduction",
                "The video provides only very limited information about the robot. The hardware has "
                "been listed, but the robot is not visible and no innovations have been included. The "
                "programming class is not included.",
                "The video provides enough information about the robot. Hardware, innovations and "
                "programming class will be mentioned, but do not use the robot to present them.",
                "The video clearly introduces the robot. The team uses the robot to showcase its "
                "hardware, innovations and programming class.",
                zero="The Robot Introduction section is not included.",
            ),
            q(
                "3. Robot in action",
                "The video shows the robot in action only with diagrams.",
                "In the video, the robot is doing a demo, but there is no further information or "
                "explanation.",
                "In the video, the robot is doing a demo while the team is providing information.",
                zero="The Robot In Action section is not included.",
            ),
            q(
                "4. Future plans",
                "The video provides only very limited information about the team's future plans.",
                "The video provides enough information about the team's future plans.",
                "The video clearly introduces the team's future plans.",
                zero="The Future Plans section is not included.",
            ),
        ],
    )
]


# ---------------------------------------------------------------------------
# Templates.
# ---------------------------------------------------------------------------


def _file_blocks(title, label):
    return [
        {
            "block_id": "main",
            "title": title,
            "questions": [
                {"question_id": "file", "type": "file", "title": f"{label} (file)", "required": False}
            ],
        }
    ]


def rescue_template(name, description, rubric, *, hand_in_title, formats, max_file_mb):
    return {
        "name": name,
        "description": f"<p>{description} {RULES_NOTE}</p>",
        "hand_in": "file",
        "formats": formats,
        "max_file_mb": max_file_mb,
        "blocks": _file_blocks(hand_in_title, hand_in_title),
        "requirement": "required",
        "counts_toward_ranking": True,
        "unscored": False,
        "scope": "league",
        "sport": "rescue",
        "score_mode": "normalized",
        "rubric": [
            {**section, "questions": deepcopy(section["questions"])} for section in rubric
        ],
        "scoring": {"levels": list(range(7))},
    }


def rescue_templates(season, league_label):
    sim = season == SIM
    tdp, poster = (TDP_SIM, POSTER_SIM) if sim else (TDP_LINE_MAZE, POSTER_LINE_MAZE)
    return [
        rescue_template(
            f"Technical description paper ({season})",
            f"The technical description paper of {league_label}, graded 0-6 on each key element. It "
            "counts 60% of the rubrics score. Teams fill in the organiser's web form or follow its PDF "
            "template; a paper that does not follow it scores 0.",
            tdp,
            hand_in_title="Technical description paper",
            formats=["pdf"],
            max_file_mb=20,
        ),
        rescue_template(
            f"Poster ({season})",
            f"The team poster of {league_label} (at most A1, 60 x 84 cm), graded 0-6 on each key "
            "element. It counts 20% of the rubrics score.",
            poster,
            hand_in_title="Poster",
            formats=["pdf", "png", "jpg"],
            max_file_mb=20,
        ),
        rescue_template(
            f"Presentation video ({season})",
            f"The presentation video of {league_label}: 5 to 7 minutes, in English, .mp4 up to 500 MB "
            "(only the first 7 minutes count). It counts 20% of the rubrics score.",
            VIDEO,
            hand_in_title="Presentation video",
            formats=["mp4"],
            max_file_mb=500,
        ),
    ]


def soccer_templates():
    """The 2025 soccer TDP form and poster: the rubric rows of the 2026 seed (0008), whose text
    is unchanged, without its bonus questions."""
    seed = import_module("documents.migrations.0008_seed_document_types").SITE_TYPES
    by_key = {spec["key"]: spec for spec in seed}
    templates = []
    for key, name, note in (
        (
            "tdp",
            "Technical description paper (Soccer 2025)",
            "The 2025 TDP form, graded Developing 0, Satisfactory 1, Proficient 3, Excellent 5.",
        ),
        (
            "poster",
            "Poster (Soccer 2025)",
            "The 2025 team poster (at most A1, 70.7 cm high x 100 cm wide, landscape), graded "
            "Developing 0, Satisfactory 1, Proficient 3, Excellent 5.",
        ),
    ):
        spec = deepcopy(by_key[key])
        rubric = spec["rubric"]
        for section in rubric:
            section["questions"] = [
                {k: v for k, v in item.items() if k != "bonus"}
                for item in section["questions"]
                if not item["client_key"].startswith("bonus-")
            ]
        templates.append(
            {
                "name": name,
                "description": f"<p>{note}</p>",
                "hand_in": spec["hand_in"],
                "formats": spec["formats"],
                "max_file_mb": spec["max_file_mb"],
                "blocks": spec["blocks"],
                "requirement": "required",
                "counts_toward_ranking": True,
                "unscored": False,
                "scope": "league",
                "sport": "soccer",
                "score_mode": "absolute",
                "rubric": rubric,
                "scoring": {"levels": [0, 1, 3, 5]},
            }
        )
    return templates


def all_templates():
    return [
        *rescue_templates(LINE_MAZE, "Rescue Line and Rescue Maze (one shared set)"),
        *rescue_templates(SIM, "Rescue Simulation"),
        *soccer_templates(),
    ]


def add_templates(apps, schema_editor=None):
    """Create or update each template by (site, year, name); returns the number written."""
    DocumentType = apps.get_model("documents", "DocumentType")
    templates = all_templates()
    for spec in templates:
        name = spec.pop("name")
        DocumentType.objects.update_or_create(
            tournament=None,
            year=YEAR,
            name=name,
            defaults={**spec, "late_policy": "accept_late"},
        )
    return len(templates)


def remove_templates(apps, schema_editor=None):
    """Drop the templates no tournament has a copy of; copies keep their own data."""
    DocumentType = apps.get_model("documents", "DocumentType")
    names = [spec["name"] for spec in all_templates()]
    DocumentType.objects.filter(
        tournament__isnull=True, year=YEAR, name__in=names, copies__isnull=True
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("documents", "0016_rename_bonus_questions")]

    operations = [migrations.RunPython(add_templates, remove_templates)]
