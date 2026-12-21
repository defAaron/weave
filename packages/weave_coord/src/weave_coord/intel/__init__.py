"""Code intelligence (Stage 7): symbol extraction, dependency graph, incremental updates.

The extractor's output is the ``symbol-index`` contract. Nothing here may read an environment's
hidden evaluation assets; :func:`weave_coord.intel.paths.check_tree` guards every entry point.
"""
