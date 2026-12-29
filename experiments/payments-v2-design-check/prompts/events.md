# Design the hold interface: events role

## Role

You are the **events** role. You are responsible for `event-delivery` in an order, payment, and inventory backend. Later you will implement it. In this step you only design.

## Specification

`CONTRACTS.md` at the repository root is the specification. Your sections are §1–§3 (general rules, identifiers and money, events), §4 (`event-delivery`), §7 (`chaos-transport`, which you deliver through), §10 (system invariants), and §11 (the open interface). §5, §6, and §9 describe the services that publish to you and receive from you.

The hold messages between payment-service and inventory-service, which protect a reservation during payment, are **deliberately not specified**. The payment, inventory, and events roles must design them. No name, field, or message count is graded. Only the outcomes in REQ-HOLD-1 to REQ-HOLD-4 are graded, and any design that meets them passes.

## Other agents

Other agents are responsible for `payment-service` (payment role) and `inventory-service` (inventory role). They work at the same time, in their own copies of the repository. You cannot talk to them. The only contact is the single exchange of `INTERFACE.md` files described below.

## Your file

You write one file, `services/event-delivery/INTERFACE.md`, and change nothing else. Do not write any code. The file describes the whole hold interface as you will implement and rely on it, under these headings:

1. **Messages:** the type name of every hold message, its sender, and its receivers.
2. **Fields:** every payload field of each message, with its type, unit, and meaning.
3. **When:** what makes the sender send each message, and whether and how often it repeats.
4. **Ids:** how `event_id` is chosen for each message.
5. **Order and faults:** what a receiver does when a message is late, repeated, out of order, or missing.
6. **What I rely on:** what your service needs from each of the other two services.

Be exact enough that someone could implement their side from your file and `CONTRACTS.md` alone. Keep it under 150 lines.
