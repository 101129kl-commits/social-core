"""Facebook pack (arrives in M2). M0.1 only parks the providers here.

The provider implementations below are the ones fb2 shipped (browser + Graph
API). The pack manifest (capabilities, prompt, gate atoms, person statuses,
pace classes, presentation/verbs, doctor checks) is M2's job; until then the
core keeps calling providers by name through soc.core.providers.
"""

id = "facebook"
display_name = "Facebook (groups, Pages, profile)"

PACK_PATH = id
