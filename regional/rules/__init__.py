"""A region's election rules: who may stand and who votes, each a graph of the rule-graph
engine (``core.rule_graph``) kept in the bylaws.

* ``defaults``: the rules there are and their default graphs;
* ``facts``: the facts about a person, read from the region's data at one place;
* ``evaluation``: the answer of a rule for a person, and the reasons as sentences;
* ``sentences``: a rule as a sentence;
* ``federation``: what the Federation requires of the rules;
* ``in_force``: the rules of the bylaws in force.
"""
