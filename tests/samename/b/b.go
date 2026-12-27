// Package b declares struct types whose bare names package a declares too
// (see package a).
package b

// Point has the same bare name as a.Point and another shape.
type Point struct{ Name string }

// Pair has the same bare name as a.Pair, and the same fields in another order.
type Pair struct{ Y, X int }

// Same has the same bare name and the same definition as a.Same.
type Same struct{ X int }
