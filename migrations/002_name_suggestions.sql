-- Exercise-name suggestions (#241): every name as it was typed, broken into movement + modifiers, with a
-- suggested consistent name. Suggestions come from a model (suggested_by); a person reviews them (status).
-- This is the labelled data the name classifier trains on, and what fills training.lifts / lift_names once
-- the lists are agreed. Loaded by scripts/name_suggestions.py; re-loading never overwrites a reviewed row.
--
-- movement:   squat, hinge, lunge, push, pull, carry, core, plus the isolation ones (elbow flexion, elbow
--             extension, shoulder raise, chest fly, reverse fly, knee flexion, knee extension, calf, ...)
-- angle:      push and pull only: horizontal, incline, decline, vertical
-- equipment:  barbell, dumbbell, kettlebell, cable, machine, smith machine, band, bodyweight, ez bar, ...
-- modifiers:  how it's done: pause, speed, close grip, single arm, seated, assisted, weighted, ...
-- All four lists are a draft: free text for now, made strict once they settle.

CREATE TABLE IF NOT EXISTS training.name_suggestions (
    typed_name     text PRIMARY KEY,
    uses           integer NOT NULL,
    suggested_name text,
    movement       text,
    angle          text,
    equipment      text,
    modifiers      text[] NOT NULL DEFAULT '{}',
    confidence     text CHECK (confidence IN ('high', 'medium', 'low')),
    suggested_by   text NOT NULL,
    status         text NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested', 'accepted', 'fixed')),
    note           text,
    reviewed_at    timestamptz
);
