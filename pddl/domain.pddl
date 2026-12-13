; ReplanCell: a small manufacturing cell.
; AGVs move parts between a raw-material buffer, a CNC station, an oven station
; and storage. Fixed robot arms load and unload the machines.
; Each part goes: raw -> machined (CNC) -> treated (oven) -> stored.
; Only treated parts can be stored, so the goal (stored ?p) cannot be reached
; by dropping a raw part at the storage location.
;
; PDDL 2.1 durative actions + static numeric functions for durations.
; Timed initial literals (PDDL 2.2) are used in replanning problems to encode
; committed (already running) actions and known future events such as repairs.

(define (domain replancell)
  (:requirements :strips :typing :durative-actions :numeric-fluents
                 :timed-initial-literals)

  (:types agv arm machine location part)

  (:predicates
    (agv-at ?v - agv ?l - location)
    (agv-empty ?v - agv)
    (agv-carrying ?v - agv ?p - part)
    (link ?from ?to - location)
    (part-at ?p - part ?l - location)
    (arm-at ?a - arm ?l - location)
    (arm-free ?a - arm)
    (machine-at ?m - machine ?l - location)
    (machine-free ?m - machine)   ; no part inside
    (machine-idle ?m - machine)   ; not currently processing
    (machine-up ?m - machine)     ; not broken
    (is-cnc ?m - machine)
    (is-oven ?m - machine)
    (part-in ?p - part ?m - machine)
    (raw ?p - part)
    (machined ?p - part)
    (treated ?p - part)
    (stored ?p - part)
    (is-storage ?l - location))

  (:functions
    (travel-time ?from ?to - location)
    (process-time ?m - machine ?p - part)
    (handle-time ?a - arm))

  (:durative-action move
    :parameters (?v - agv ?from ?to - location)
    :duration (= ?duration (travel-time ?from ?to))
    :condition (and (at start (agv-at ?v ?from))
                    (at start (link ?from ?to)))
    :effect (and (at start (not (agv-at ?v ?from)))
                 (at end (agv-at ?v ?to))))

  (:durative-action load-agv
    :parameters (?v - agv ?p - part ?l - location)
    :duration (= ?duration 1)
    :condition (and (at start (agv-at ?v ?l))
                    (at start (part-at ?p ?l))
                    (at start (agv-empty ?v))
                    (over all (agv-at ?v ?l)))
    :effect (and (at start (not (part-at ?p ?l)))
                 (at start (not (agv-empty ?v)))
                 (at end (agv-carrying ?v ?p))))

  (:durative-action unload-agv
    :parameters (?v - agv ?p - part ?l - location)
    :duration (= ?duration 1)
    :condition (and (at start (agv-at ?v ?l))
                    (at start (agv-carrying ?v ?p))
                    (over all (agv-at ?v ?l)))
    :effect (and (at start (not (agv-carrying ?v ?p)))
                 (at end (part-at ?p ?l))
                 (at end (agv-empty ?v))))

  (:durative-action load-machine
    :parameters (?a - arm ?p - part ?m - machine ?l - location)
    :duration (= ?duration (handle-time ?a))
    :condition (and (at start (arm-at ?a ?l))
                    (at start (machine-at ?m ?l))
                    (at start (part-at ?p ?l))
                    (at start (arm-free ?a))
                    (at start (machine-free ?m)))
    :effect (and (at start (not (arm-free ?a)))
                 (at start (not (machine-free ?m)))
                 (at start (not (part-at ?p ?l)))
                 (at end (part-in ?p ?m))
                 (at end (arm-free ?a))))

  (:durative-action cnc-process
    :parameters (?m - machine ?p - part)
    :duration (= ?duration (process-time ?m ?p))
    :condition (and (at start (is-cnc ?m))
                    (at start (part-in ?p ?m))
                    (at start (raw ?p))
                    (at start (machine-idle ?m))
                    (at start (machine-up ?m))
                    (over all (machine-up ?m))
                    (over all (part-in ?p ?m)))
    :effect (and (at start (not (machine-idle ?m)))
                 (at end (not (raw ?p)))
                 (at end (machined ?p))
                 (at end (machine-idle ?m))))

  (:durative-action oven-treat
    :parameters (?m - machine ?p - part)
    :duration (= ?duration (process-time ?m ?p))
    :condition (and (at start (is-oven ?m))
                    (at start (part-in ?p ?m))
                    (at start (machined ?p))
                    (at start (machine-idle ?m))
                    (at start (machine-up ?m))
                    (over all (machine-up ?m))
                    (over all (part-in ?p ?m)))
    :effect (and (at start (not (machine-idle ?m)))
                 (at end (not (machined ?p)))
                 (at end (treated ?p))
                 (at end (machine-idle ?m))))

  (:durative-action unload-machine
    :parameters (?a - arm ?p - part ?m - machine ?l - location)
    :duration (= ?duration (handle-time ?a))
    :condition (and (at start (arm-at ?a ?l))
                    (at start (machine-at ?m ?l))
                    (at start (part-in ?p ?m))
                    (at start (arm-free ?a))
                    (at start (machine-idle ?m)))
    :effect (and (at start (not (arm-free ?a)))
                 (at start (not (part-in ?p ?m)))
                 (at end (part-at ?p ?l))
                 (at end (arm-free ?a))
                 (at end (machine-free ?m))))

  (:durative-action store
    :parameters (?v - agv ?p - part ?l - location)
    :duration (= ?duration 1)
    :condition (and (at start (is-storage ?l))
                    (at start (agv-at ?v ?l))
                    (at start (agv-carrying ?v ?p))
                    (at start (treated ?p))
                    (over all (agv-at ?v ?l)))
    :effect (and (at start (not (agv-carrying ?v ?p)))
                 (at end (stored ?p))
                 (at end (agv-empty ?v))))
)
