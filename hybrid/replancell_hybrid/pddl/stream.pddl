(define (stream oven)
  ; A set-point that keeps one part inside its window.
  (:stream sample-temp
    :inputs (?p)
    :domain (Part ?p)
    :outputs (?t)
    :certified (and (Temp ?t) (Admissible ?p ?t)))

  ; A set-point inside the intersection of two parts' windows.
  (:stream sample-common
    :inputs (?p ?q)
    :domain (Pair ?p ?q)
    :outputs (?t)
    :certified (and (Temp ?t) (Admissible ?p ?t) (Admissible ?q ?t)))

  (:function (RampTime ?t1 ?t2) (and (Temp ?t1) (Temp ?t2)))
  (:function (Soak ?p ?t) (Admissible ?p ?t))
  (:function (Soak2 ?p ?q ?t) (and (Pair ?p ?q) (Admissible ?p ?t) (Admissible ?q ?t)))
)
