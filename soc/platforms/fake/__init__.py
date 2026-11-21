"""The `fake` + `file_import` providers: scripted stand-ins for a real platform.

They are a pack (not core) on purpose: the whole suite runs offline through
them, and a platform pack that cannot be simulated cannot be trusted. They
ship the same interfaces a real platform must ship, which is what makes the
conformance suite (M4) meaningful.
"""

id = "fake"
display_name = "Scripted fixture platform (tests, dry deployments)"
