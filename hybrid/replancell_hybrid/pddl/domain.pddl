; Heat treatment in one oven. The discrete choices are which parts share a
; batch and in which order batches run; the continuous ones are the oven
; set-points, which come from streams. Cost is time, and the oven is a single
; resource, so the plan cost is the makespan of the treatment.
(define (domain oven)
  (:requirements :strips :equality :action-costs)
  (:predicates
    (Part ?p) (Temp ?t) (Pair ?p ?q)
    (Admissible ?p ?t)          ; certified: ?t keeps ?p inside its window
    (OvenAt ?t) (Pending ?p) (Done ?p))
  (:functions
    (RampTime ?t1 ?t2)          ; depends on the oven's heating and cooling rates
    (Soak ?p ?t)                ; one part, set-point ?t (includes handling)
    (Soak2 ?p ?q ?t)            ; two parts in one batch
    (total-cost))

  (:action set-temp
    :parameters (?t1 ?t2)
    :precondition (and (OvenAt ?t1) (Temp ?t1) (Temp ?t2) (not (= ?t1 ?t2)))
    :effect (and (OvenAt ?t2) (not (OvenAt ?t1))
                 (increase (total-cost) (RampTime ?t1 ?t2))))

  (:action treat
    :parameters (?p ?t)
    :precondition (and (Pending ?p) (Admissible ?p ?t) (OvenAt ?t))
    :effect (and (Done ?p) (not (Pending ?p))
                 (increase (total-cost) (Soak ?p ?t))))

  (:action treat2
    :parameters (?p ?q ?t)
    :precondition (and (Pair ?p ?q) (Pending ?p) (Pending ?q)
                       (Admissible ?p ?t) (Admissible ?q ?t) (OvenAt ?t))
    :effect (and (Done ?p) (Done ?q) (not (Pending ?p)) (not (Pending ?q))
                 (increase (total-cost) (Soak2 ?p ?q ?t))))
)
