// Package a declares struct types whose bare names package b declares too.
// gob names a struct type by its bare name, so a.Point and b.Point both
// travel as "Point", with distinct type IDs: the fixtures check that pygob
// keeps them apart when it re-encodes them.
package a

// Point has the same bare name as b.Point and another shape.
type Point struct{ X int }

// Pair has the same bare name as b.Pair, and the same fields in another order.
type Pair struct{ X, Y int }

// Same has the same bare name and the same definition as b.Same.
type Same struct{ X int }
