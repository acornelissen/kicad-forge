"""Sourcing: querying part suppliers for stock and price.

Stateless by design - this package never caches or persists anything. Every
call re-queries live. See kforge.source.jlcpcb for the JLCPCB assembly-parts
catalogue lookup and kforge.gates.src_live for the gate that uses it.
"""
