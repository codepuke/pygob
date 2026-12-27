// Package main generates gob test fixtures for the pygob test suite.
// Run from the project root with: go -C tests run generate_testdata.go
// (tests/ holds the Go module, so the fixtures land in tests/testdata).
package main

import (
	"bytes"
	"encoding/gob"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"sort"
	"strconv"
	"time"

	"github.com/google/uuid"

	"github.com/codepuke/pygob/tests/samename/a"
	"github.com/codepuke/pygob/tests/samename/b"
)

// --- Struct types used as test data ---

// Point is a simple two-field struct used in many tests.
type Point struct {
	X int
	Y int
}

// MixedStruct has fields of several different types.
type MixedStruct struct {
	Name   string
	Age    int
	Score  float64
	Active bool
}

// NestedStruct contains another struct as a field.
type NestedStruct struct {
	Label  string
	Origin Point
}

// PartialStruct is encoded with some fields left at their zero value.
type PartialStruct struct {
	Name  string
	Value int
	Extra float64
}

// Container holds an interface{} field so we can test interface encoding.
type Container struct {
	Name  string
	Value interface{}
}

// HasUUID wraps a uuid.UUID field to test BinaryMarshaler encoding.
type HasUUID struct {
	ID uuid.UUID
}

// --- Types for nested interface values ---
// An interface value whose concrete type the stream has not defined carries
// that type's definition: at the top level the encoder ends the message after
// it and the value continues in a later message; inside another interface's
// value the definition is written inline, splitting that value into chunks.

// Leaf is the innermost concrete value.
type Leaf struct{ X int }

// Inner holds an interface inside an interface value.
type Inner struct{ J interface{} }

// Outer is the top-level value: an interface field followed by another field,
// so a decoder that loses its place after the interface loses Tail too.
type Outer struct {
	I    interface{}
	Tail string
}

// L1, L2 and L3 nest interfaces three levels below Outer.
type L1 struct{ A interface{} }
type L2 struct{ B interface{} }
type L3 struct{ C interface{} }

// Bag holds interfaces in a slice and a map.
type Bag struct {
	Items  []interface{}
	ByName map[string]interface{}
}

// PtrPoint is registered as a pointer, gob.Register(&PtrPoint{}), so its
// interface values carry the name "*main.PtrPoint".
type PtrPoint struct {
	X int
	Y int
}

// --- Recursive types ---

// Node is a linked list through a pointer.
type Node struct {
	V    int
	Next *Node
}

// Tree recurses through a slice of itself.
type Tree struct {
	Name string
	Kids []Tree
}

// S is a slice of itself, with no struct in between.
type S []S

// Rec holds an S, so its schema has to describe one.
type Rec struct{ Nest S }

// M is a map of itself, with no struct in between.
type M map[string]M

// A is an array of slices of itself.
type A [2][]A

// Cycles holds an S, an M and an A, so its schema has to describe each.
type Cycles struct {
	S S
	M M
	A A
}

// --- Marshaler fields ---

// Event holds two marshaler fields: time.Time is a GobEncoder and uuid.UUID
// a BinaryMarshaler.
type Event struct {
	At time.Time
	ID uuid.UUID
}

// PtrEvent holds a *time.Time. Go sends a marshaler reached through a
// pointer without its type name, so the value decodes as a GobEncoded named
// "", which no codec claims.
type PtrEvent struct {
	At *time.Time
}

// --- Composite map keys ---

// Span is first reached as a map key, so Go sends its type with an empty
// name; it holds a struct and an array, which decode hashable inside a key.
type Span struct {
	From  Point
	Steps [2]int
}

// --- Absent arrays ---

// PA holds an array through a pointer. Go omits a nil *[3]int, the only way
// an array field goes unsent, so A decodes to None; a non-nil pointer to a
// zero array is sent, all three elements.
type PA struct {
	A *[3]int
	B int
}

// VA holds the array itself, which Go always sends, zero or not.
type VA struct {
	A [3]int
	B int
}

// PK is a map key with a slice and a map field. Go cannot compare slices or
// maps, so a key holds them only through pointers; nil ones are not sent.
type PK struct {
	N int
	S *[]int
	M *map[string]int
}

// --- Empty and nil collections in struct fields ---

// Maps holds an empty map, a nil map, an empty slice and a nil slice. Go
// sends an empty map (count 0) but omits a nil one, and omits a slice of
// either kind, so only E arrives, with X.
type Maps struct {
	E map[string]int
	N map[string]int
	S []int
	T []int
	X int
}

// mapsView renders a Maps as JSON-ready data: which of its collections are
// nil, and X. It matches mapsView in go_verify.
func mapsView(m Maps) J {
	return J{"E_nil": m.E == nil, "N_nil": m.N == nil, "S_nil": m.S == nil, "T_nil": m.T == nil, "X": m.X}
}

// --- Map keys that are distinct in Go and equal as Python datetimes ---

// KeyT is a map key holding a time.Time, which travels named inside a key
// struct, so DEFAULT_CODECS decodes it to a datetime. Two of timeKeys's keys
// are one instant in two zones, and two are a nanosecond apart: Go keeps four
// entries, and four datetimes would be two.
type KeyT struct {
	N int
	T time.Time
}

func timeKeys() map[KeyT]int {
	t := time.Date(2024, 1, 2, 3, 4, 5, 0, time.UTC)
	return map[KeyT]int{
		{N: 1, T: t}: 1,
		{N: 1, T: t.In(time.FixedZone("CET", 3600))}: 2,
		{N: 2, T: t.Add(1)}:                          3,
		{N: 2, T: t.Add(2)}:                          4,
	}
}

// pkEntries renders a map[PK]int as JSON-ready data: its entries, each the
// key rendered by tree (which follows the pointers, where fmt.Sprint would
// print their addresses) and the value, in order of the key's N. It matches
// pkEntries in go_verify.
func pkEntries(m map[PK]int) []interface{} {
	keys := make([]PK, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool { return keys[i].N < keys[j].N })
	out := []interface{}{}
	for _, k := range keys {
		out = append(out, []interface{}{tree(reflect.ValueOf(k)), m[k]})
	}
	return out
}

// --- Struct types that share a bare name ---
// gob names a struct type by its bare name, so a.Point and b.Point both
// travel as "Point", with distinct type IDs.

// SameName holds two types named Point, of different shapes.
type SameName struct {
	A a.Point
	B b.Point
}

// SamePair holds two types named Pair, with the same fields in another
// order, so mixing them up swaps the values silently.
type SamePair struct {
	A a.Pair
	B b.Pair
}

// Box holds an interface.
type Box struct{ V interface{} }

// SameShape holds two types named Same with one definition, also as a map's
// key and value. They may share one type ID, and Go still reads each.
type SameShape struct {
	A a.Same
	B b.Same
	M map[a.Same]b.Same
}

// registerSameName registers the types above that go in interfaces, under
// short names (gob.Register would name them by their package paths).
func registerSameName() {
	gob.RegisterName("a.Point", a.Point{})
	gob.RegisterName("b.Point", b.Point{})
	gob.RegisterName("a.Same", a.Same{})
	gob.RegisterName("b.Same", b.Same{})
}

// --- Interface values that keep their Go names ---

// Celsius is a named basic type: it travels as a float64, and only its
// registered name, "main.Celsius", says what it is.
type Celsius float64

// registerFresh registers what the interface_wrapped stream puts in
// interfaces, other than what Go registers itself (basic types and slices
// of them).
func registerFresh() {
	gob.Register(Celsius(0))
	gob.Register(Point{})
	gob.Register(&PtrPoint{})
	gob.Register(Leaf{})
	gob.Register(Container{})
	gob.Register(time.Time{})
	gob.Register(map[string]int{})
	gob.Register(map[string]interface{}{})
	gob.Register([]interface{}{})
	gob.Register(S{})
	gob.Register(M{})
	gob.Register(A{})
}

// freshValues returns the values of the fixtures a fresh process of this
// program writes (see genFresh), each as a top-level interface value.
func freshValues(name string) []interface{} {
	switch name {
	case "interface_wrapped":
		return []interface{}{
			42,
			[]int{1, 2},
			map[string]int{"a": 1},
			Celsius(21.5),
			time.Date(2024, 1, 2, 3, 4, 5, 0, time.UTC),
			Point{X: 3, Y: 4},
			&PtrPoint{X: 5, Y: 6},
			S{S{}, S{S{}}},
			M{"a": M{"b": nil}},
			A{{A{}}, nil},
			Container{Name: "box", Value: Celsius(1.5)},
			[]interface{}{Leaf{X: 1}, 5, nil, []interface{}{"deep", int64(7)}},
			map[string]interface{}{"k": uint8(9)},
		}
	}
	log.Fatalf("no fresh stream named %q", name)
	return nil
}

// --- The zero-value budget ---

// Wide300 has 300 int fields, F0 to F299. A slice of zero Wide300 values
// costs one byte per element and spends 300 slots of a decoder's zero-value
// budget per element.
type Wide300 struct {
	F0, F1, F2, F3, F4, F5, F6, F7, F8, F9, F10, F11, F12, F13, F14, F15, F16, F17, F18, F19                               int
	F20, F21, F22, F23, F24, F25, F26, F27, F28, F29, F30, F31, F32, F33, F34, F35, F36, F37, F38, F39                     int
	F40, F41, F42, F43, F44, F45, F46, F47, F48, F49, F50, F51, F52, F53, F54, F55, F56, F57, F58, F59                     int
	F60, F61, F62, F63, F64, F65, F66, F67, F68, F69, F70, F71, F72, F73, F74, F75, F76, F77, F78, F79                     int
	F80, F81, F82, F83, F84, F85, F86, F87, F88, F89, F90, F91, F92, F93, F94, F95, F96, F97, F98, F99                     int
	F100, F101, F102, F103, F104, F105, F106, F107, F108, F109, F110, F111, F112, F113, F114, F115, F116, F117, F118, F119 int
	F120, F121, F122, F123, F124, F125, F126, F127, F128, F129, F130, F131, F132, F133, F134, F135, F136, F137, F138, F139 int
	F140, F141, F142, F143, F144, F145, F146, F147, F148, F149, F150, F151, F152, F153, F154, F155, F156, F157, F158, F159 int
	F160, F161, F162, F163, F164, F165, F166, F167, F168, F169, F170, F171, F172, F173, F174, F175, F176, F177, F178, F179 int
	F180, F181, F182, F183, F184, F185, F186, F187, F188, F189, F190, F191, F192, F193, F194, F195, F196, F197, F198, F199 int
	F200, F201, F202, F203, F204, F205, F206, F207, F208, F209, F210, F211, F212, F213, F214, F215, F216, F217, F218, F219 int
	F220, F221, F222, F223, F224, F225, F226, F227, F228, F229, F230, F231, F232, F233, F234, F235, F236, F237, F238, F239 int
	F240, F241, F242, F243, F244, F245, F246, F247, F248, F249, F250, F251, F252, F253, F254, F255, F256, F257, F258, F259 int
	F260, F261, F262, F263, F264, F265, F266, F267, F268, F269, F270, F271, F272, F273, F274, F275, F276, F277, F278, F279 int
	F280, F281, F282, F283, F284, F285, F286, F287, F288, F289, F290, F291, F292, F293, F294, F295, F296, F297, F298, F299 int
}

// J is a convenience alias for building JSON sidecar objects.
type J = map[string]interface{}

func main() {
	// "wide300 n" writes make([]Wide300, n) to stdout; see genWide300.
	if len(os.Args) == 3 && os.Args[1] == "wide300" {
		n, err := strconv.Atoi(os.Args[2])
		must(err)
		must(gob.NewEncoder(os.Stdout).Encode(make([]Wide300, n)))
		return
	}
	// "timekeys" writes timeKeys(), sorted, as a fresh process encodes it,
	// so time.Time travels with its name.
	if len(os.Args) == 2 && os.Args[1] == "timekeys" {
		_, err := os.Stdout.Write(sortedMapStream(timeKeys()))
		must(err)
		return
	}
	// "fresh name" writes freshValues(name) to stdout; see genFresh.
	if len(os.Args) == 3 && os.Args[1] == "fresh" {
		registerFresh()
		enc := gob.NewEncoder(os.Stdout)
		for _, v := range freshValues(os.Args[2]) {
			x := v
			must(enc.Encode(&x))
		}
		return
	}

	// Register concrete types that may appear inside interface{} fields.
	gob.Register(Point{})
	gob.Register(Leaf{})
	gob.Register(Inner{})
	gob.Register(L1{})
	gob.Register(L2{})
	gob.Register(L3{})
	gob.Register(Bag{})
	gob.Register([]interface{}{})
	gob.Register(map[string]interface{}{})
	gob.Register(Span{})
	gob.Register(&PtrPoint{})
	registerSameName()

	dir := "testdata"
	if err := os.MkdirAll(dir, 0755); err != nil {
		log.Fatalf("mkdir %s: %v", dir, err)
	}

	// --- Scalar booleans ---

	gen(dir, "scalar_bool_true",
		func(e *gob.Encoder) { must(e.Encode(true)) },
		J{"type": "bool", "value": true})

	gen(dir, "scalar_bool_false",
		func(e *gob.Encoder) { must(e.Encode(false)) },
		J{"type": "bool", "value": false})

	// --- Scalar signed integers ---

	gen(dir, "scalar_int_zero",
		func(e *gob.Encoder) { must(e.Encode(int(0))) },
		J{"type": "int", "value": 0})

	gen(dir, "scalar_int_positive",
		func(e *gob.Encoder) { must(e.Encode(int(42))) },
		J{"type": "int", "value": 42})

	gen(dir, "scalar_int_negative",
		func(e *gob.Encoder) { must(e.Encode(int(-42))) },
		J{"type": "int", "value": -42})

	gen(dir, "scalar_int_large",
		func(e *gob.Encoder) { must(e.Encode(int(1 << 60))) },
		J{"type": "int", "value": int64(1 << 60)})

	// --- Scalar unsigned integers ---

	gen(dir, "scalar_uint",
		func(e *gob.Encoder) { must(e.Encode(uint(42))) },
		J{"type": "uint", "value": uint64(42)})

	gen(dir, "scalar_uint_large",
		func(e *gob.Encoder) { must(e.Encode(uint(1 << 63))) },
		J{"type": "uint", "value": uint64(1 << 63)})

	// --- Scalar floats ---

	gen(dir, "scalar_float",
		func(e *gob.Encoder) { must(e.Encode(float64(3.14159))) },
		J{"type": "float", "value": 3.14159})

	gen(dir, "scalar_float_zero",
		func(e *gob.Encoder) { must(e.Encode(float64(0.0))) },
		J{"type": "float", "value": 0.0})

	gen(dir, "scalar_float_negative",
		func(e *gob.Encoder) { must(e.Encode(float64(-273.15))) },
		J{"type": "float", "value": -273.15})

	// --- Scalar complex ---

	gen(dir, "scalar_complex",
		func(e *gob.Encoder) { must(e.Encode(complex128(1 + 2i))) },
		J{"type": "complex", "value": J{"real": 1.0, "imag": 2.0}})

	// --- Scalar strings ---

	gen(dir, "scalar_string",
		func(e *gob.Encoder) { must(e.Encode("hello, 世界")) },
		J{"type": "string", "value": "hello, 世界"})

	gen(dir, "scalar_string_empty",
		func(e *gob.Encoder) { must(e.Encode("")) },
		J{"type": "string", "value": ""})

	// --- Scalar bytes ---
	// json.Marshal encodes []byte as base64; Python tests must base64-decode.

	gen(dir, "scalar_bytes",
		func(e *gob.Encoder) { must(e.Encode([]byte("hello"))) },
		J{"type": "bytes", "value": []byte("hello")})

	// --- Structs ---

	gen(dir, "struct_simple",
		func(e *gob.Encoder) { must(e.Encode(Point{X: 22, Y: 33})) },
		J{
			"type":     "struct",
			"gob_type": "Point",
			"value":    J{"X": 22, "Y": 33},
			"fields":   J{"X": "int", "Y": "int"},
		})

	gen(dir, "struct_mixed",
		func(e *gob.Encoder) {
			must(e.Encode(MixedStruct{Name: "Alice", Age: 30, Score: 9.5, Active: true}))
		},
		J{
			"type":     "struct",
			"gob_type": "MixedStruct",
			"value":    J{"Name": "Alice", "Age": 30, "Score": 9.5, "Active": true},
			"fields":   J{"Name": "string", "Age": "int", "Score": "float", "Active": "bool"},
		})

	gen(dir, "struct_nested",
		func(e *gob.Encoder) {
			must(e.Encode(NestedStruct{Label: "test", Origin: Point{X: 1, Y: 2}}))
		},
		J{
			"type":     "struct",
			"gob_type": "NestedStruct",
			"value":    J{"Label": "test", "Origin": J{"X": 1, "Y": 2}},
			"fields":   J{"Label": "string", "Origin": "Point"},
		})

	// PartialStruct encoded with Value=0 and Extra=0.0; gob omits zero fields on
	// the wire, so the decoder must supply Python zero values for missing fields.
	gen(dir, "struct_zero_fields",
		func(e *gob.Encoder) {
			must(e.Encode(PartialStruct{Name: "Bob"}))
		},
		J{
			"type":     "struct",
			"gob_type": "PartialStruct",
			"value":    J{"Name": "Bob", "Value": 0, "Extra": 0.0},
			"fields":   J{"Name": "string", "Value": "int", "Extra": "float"},
		})

	// --- Slices ---

	gen(dir, "slice_int",
		func(e *gob.Encoder) { must(e.Encode([]int{1, 2, 3})) },
		J{"type": "slice", "elem_type": "int", "value": []int{1, 2, 3}})

	gen(dir, "slice_string",
		func(e *gob.Encoder) { must(e.Encode([]string{"a", "b", "c"})) },
		J{"type": "slice", "elem_type": "string", "value": []string{"a", "b", "c"}})

	gen(dir, "slice_empty",
		func(e *gob.Encoder) { must(e.Encode([]int{})) },
		J{"type": "slice", "elem_type": "int", "value": []int{}})

	// --- Array ---

	gen(dir, "array_int",
		func(e *gob.Encoder) { must(e.Encode([3]int{10, 20, 30})) },
		J{"type": "array", "elem_type": "int", "value": []int{10, 20, 30}})

	// --- Maps ---

	// A map of two or more entries has as many encodings as orders of its
	// entries; genMap keeps these fixtures deterministic.
	genMap(dir, "map_string_int", map[string]int{"one": 1, "two": 2},
		J{
			"type":      "map",
			"key_type":  "string",
			"elem_type": "int",
			"value":     map[string]int{"one": 1, "two": 2},
		})

	// map[int]string: JSON object keys are always strings, so the Python test
	// must convert them back to int. The "key_type" field signals this.
	genMap(dir, "map_int_string", map[int]string{1: "one", 2: "two"},
		J{
			"type":      "map",
			"key_type":  "int",
			"elem_type": "string",
			"value":     map[string]string{"1": "one", "2": "two"},
		})

	gen(dir, "map_empty",
		func(e *gob.Encoder) { must(e.Encode(map[string]int{})) },
		J{
			"type":      "map",
			"key_type":  "string",
			"elem_type": "int",
			"value":     map[string]int{},
		})

	// --- Nested composites ---

	gen(dir, "nested_slice_of_structs",
		func(e *gob.Encoder) {
			must(e.Encode([]Point{{X: 1, Y: 2}, {X: 3, Y: 4}}))
		},
		J{
			"type":          "slice",
			"elem_type":     "struct",
			"elem_gob_type": "Point",
			"value":         []J{{"X": 1, "Y": 2}, {"X": 3, "Y": 4}},
		})

	gen(dir, "nested_map_of_structs",
		func(e *gob.Encoder) {
			must(e.Encode(map[string]Point{"a": {X: 1, Y: 2}}))
		},
		J{
			"type":          "map",
			"key_type":      "string",
			"elem_type":     "struct",
			"elem_gob_type": "Point",
			"value":         map[string]J{"a": {"X": 1, "Y": 2}},
		})

	// --- Interface value ---
	// Container.Value is interface{}; the concrete value Point must be registered.

	gen(dir, "interface_value",
		func(e *gob.Encoder) {
			must(e.Encode(Container{Name: "test", Value: Point{X: 1, Y: 2}}))
		},
		J{
			"type":     "struct",
			"gob_type": "Container",
			"value": J{
				"Name":  "test",
				"Value": J{"gob_type": "Point", "X": 1, "Y": 2},
			},
			"fields": J{"Name": "string", "Value": "interface"},
		})

	// --- BinaryMarshaler: time.Time ---
	// time.Time implements encoding.BinaryMarshaler; gob encodes it as opaque bytes.

	goTime := time.Date(2009, time.November, 10, 23, 0, 0, 0, time.UTC)
	gen(dir, "scalar_time",
		func(e *gob.Encoder) { must(e.Encode(goTime)) },
		// Gob uses the unqualified type name; "Time" not "time.Time".
		J{"type": "gob_encoded", "gob_type": "Time", "time_unix": goTime.Unix()})

	// --- BinaryMarshaler: uuid.UUID (github.com/google/uuid) ---
	// uuid.UUID implements encoding.BinaryMarshaler (16 raw bytes).
	// The gob type name is the unqualified Go type name: "UUID".

	testUUID := uuid.MustParse("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
	gen(dir, "scalar_uuid",
		func(e *gob.Encoder) { must(e.Encode(testUUID)) },
		J{"type": "gob_encoded", "gob_type": "UUID", "uuid_str": testUUID.String()})

	gen(dir, "struct_with_uuid",
		func(e *gob.Encoder) { must(e.Encode(HasUUID{ID: testUUID})) },
		J{
			"type":     "struct",
			"gob_type": "HasUUID",
			"value":    J{"ID": J{"type": "gob_encoded", "gob_type": "UUID", "uuid_str": testUUID.String()}},
			"fields":   J{"ID": "UUID"},
		})

	// --- Multi-message stream ---
	// Two values encoded with the same Encoder so the type definition is sent
	// only once and reused on the second value.

	genMulti(dir, "multi_message",
		func(e *gob.Encoder) {
			must(e.Encode(Point{X: 1, Y: 2}))
			must(e.Encode(Point{X: 3, Y: 4}))
		},
		[]interface{}{
			J{
				"type":     "struct",
				"gob_type": "Point",
				"value":    J{"X": 1, "Y": 2},
				"fields":   J{"X": "int", "Y": "int"},
			},
			J{
				"type":     "struct",
				"gob_type": "Point",
				"value":    J{"X": 3, "Y": 4},
				"fields":   J{"X": "int", "Y": "int"},
			},
		})

	// --- Nested interface values ---
	// Each stream encodes a shape twice: the first time the concrete types'
	// definitions travel with the value, the second time they do not.

	genStream(dir, "interface_nested",
		Outer{I: Inner{J: Leaf{X: 1}}, Tail: "a"},
		Outer{I: Inner{J: Leaf{X: 2}}, Tail: "b"},
		Outer{Tail: "c"},
	)

	genStream(dir, "interface_nested_deep",
		Outer{I: L1{A: L2{B: L3{C: Leaf{X: 7}}}}, Tail: "x"},
		Outer{I: L1{A: L2{B: L3{C: Leaf{X: 8}}}}, Tail: "y"},
	)

	// Maps hold one entry each: Go's map order would make the bytes vary.
	genStream(dir, "interface_nested_collections",
		Outer{I: Bag{
			Items:  []interface{}{Leaf{X: 1}, Inner{J: Leaf{X: 2}}, 5, "s", []int{1, 2}, nil},
			ByName: map[string]interface{}{"k": Inner{J: L1{A: Leaf{X: 3}}}},
		}, Tail: "t"},
		Outer{I: Bag{
			Items:  []interface{}{Inner{J: Leaf{X: 4}}, Leaf{X: 5}},
			ByName: map[string]interface{}{"m": L1{A: 6}},
		}, Tail: "u"},
		Outer{I: []interface{}{Leaf{X: 9}, map[string]interface{}{"n": Inner{J: "deep"}}}, Tail: "v"},
		Outer{I: 42, Tail: "w"},
	)

	// Encode(&x) with x an interface sends a top-level value of type id 8
	// (interface): the value message itself is cut after the first definition.
	topLeaf, topInner := interface{}(Leaf{X: 3}), interface{}(Inner{J: L1{A: Leaf{X: 4}}})
	genStream(dir, "interface_top_level", &topLeaf, &topInner, &topLeaf)

	// --- Recursive types ---

	genStream(dir, "recursive_types",
		Node{V: 1, Next: &Node{V: 2, Next: &Node{V: 3}}},
		Tree{Name: "root", Kids: []Tree{{Name: "a"}, {Name: "b", Kids: []Tree{{Name: "c"}}}}},
		Rec{Nest: S{S{}, S{S{}}}},
	)

	// --- Marshaler fields ---
	// Times with microsecond precision, so a codec that holds microseconds
	// re-encodes them exactly. The zone offsets that are not whole minutes
	// (local mean time) use the 16-byte version 2 encoding; the last four
	// times are beyond what Python's datetime can hold.
	genEvents(dir, "marshaler_events",
		Event{At: time.Date(2009, 11, 10, 23, 0, 0, 123456000, time.UTC), ID: testUUID},
		Event{
			At: time.Date(2009, 11, 10, 18, 0, 0, 500000000, time.FixedZone("EST", -5*3600)),
			ID: uuid.MustParse("f47ac10b-58cc-4372-a567-0e02b2c3d479"),
		},
		Event{}, // both fields zero, so neither is sent
		Event{At: time.Date(1900, 1, 1, 0, 0, 0, 0, time.FixedZone("LMT", 19*60+32))},
		Event{At: time.Date(1883, 11, 18, 12, 3, 58, 0, time.FixedZone("LMT", -(4*3600+56*60+2)))},
		Event{At: time.Date(20000, 1, 1, 0, 0, 0, 0, time.UTC)},
		Event{At: time.Date(-5, 3, 1, 0, 0, 0, 0, time.UTC)},
		Event{At: time.Date(9999, 12, 31, 23, 30, 0, 0, time.UTC).In(time.FixedZone("", 3600))},
		Event{At: time.Date(2000, 1, 1, 0, 0, 0, 0, time.FixedZone("", 25*3600))},
	)

	// --- Strings that are not valid UTF-8 ---
	// A Go string may hold any bytes. Decoding these keys with replacement
	// characters would collapse them into one.
	invalid := map[string]int{"\xff": 1, "\xfe": 2}
	genMap(dir, "map_invalid_utf8_keys", invalid, J{
		"type": "custom", "checked_by": "tests/test_strings.py", "value": quotedKeys(invalid),
	})

	// --- Composite map keys ---
	// A Python dict key must be hashable: struct keys decode to
	// FrozenGobStruct, arrays to tuples, marshalers to GobEncoded.
	genMapKeys(dir, "map_struct_key", map[Point]int{{X: 1, Y: 2}: 3, {X: 3, Y: 4}: 7})
	genMapKeys(dir, "map_unnamed_struct_key", map[Span]string{
		{From: Point{X: 1, Y: 2}, Steps: [2]int{3, 4}}: "a",
		{From: Point{X: 5, Y: 6}}:                      "b",
	})
	genMapKeys(dir, "map_array_key", map[[2]int]string{{1, 2}: "a", {3, 4}: "b"})
	genMapKeys(dir, "map_uuid_key", map[uuid.UUID]int{
		testUUID: 1, uuid.MustParse("f47ac10b-58cc-4372-a567-0e02b2c3d479"): 2,
	})
	genMapKeys(dir, "map_time_key", map[time.Time]int{
		time.Date(2009, 11, 10, 23, 0, 0, 0, time.UTC):         1,
		time.Date(2009, 11, 11, 23, 0, 0, 123456000, time.UTC): 2,
	})
	// One entry: an interface key's first entry carries its type's definition.
	genMapKeys(dir, "map_interface_key", map[interface{}]int{
		Span{From: Point{X: 1, Y: 2}, Steps: [2]int{3, 4}}: 5,
	})

	// --- A nil interface as a map key ---
	// pygob decodes the nil key as None; the sidecar shows each key's type.
	nilKey := map[interface{}]int{nil: 1, "a": 2}
	genMap(dir, "map_nil_interface_key", nilKey, J{
		"type": "custom", "checked_by": "tests/test_interfaces.py", "value": typedKeys(nilKey),
	})

	// --- Registered names of structs in interfaces ---
	// Each element carries the name its type was registered under:
	// "main.Point", and "*main.PtrPoint" for a type registered as a pointer.
	genStream(dir, "interface_go_names", []interface{}{Point{X: 3, Y: 4}, &PtrPoint{X: 5, Y: 6}})

	// --- A marshaler value without its type name ---
	// Last of the time.Time values: once this process has sent time.Time
	// through a pointer or a map, it sends it unnamed everywhere.
	stamp := time.Date(2024, 1, 2, 3, 4, 5, 0, time.UTC)
	gen(dir, "marshaler_unnamed",
		func(e *gob.Encoder) { must(e.Encode(PtrEvent{At: &stamp})) },
		J{"type": "custom", "checked_by": "tests/test_marshalers.py", "unix": stamp.Unix()})

	// --- The zero-value budget threshold, shared with gobts and gobdotnet ---
	genWide300(dir, "zero_value_budget_fits", 5156)
	genWide300(dir, "zero_value_budget_exceeds", 5157)

	// --- Absent arrays: A nil, A pointing to a zero array, A a zero array ---
	genStream(dir, "array_absent", PA{B: 7}, PA{A: &[3]int{}, B: 7}, VA{B: 7})

	// --- Interface values that keep their Go names ---
	// Every value is a top-level interface value, written by a fresh process.
	genFresh(dir, "interface_wrapped")

	// Keys that are distinct in Go but equal in Python: wrapped in
	// GobInterface, the five stay apart.
	anyKeys := map[interface{}]int{"a": 5, float64(1): 4, int(1): 1, int64(1): 2, true: 3}
	genMap(dir, "map_any_distinct_keys", anyKeys, J{
		"type": "custom", "checked_by": "tests/test_wrap_interfaces.py", "value": typedKeys(anyKeys),
	})

	// --- Collections that contain themselves: in a struct, then at the top level ---
	genStream(dir, "recursive_collections",
		Cycles{S: S{S{}, S{S{}}}, M: M{"a": M{"b": nil}}, A: A{{A{}}, nil}},
		S{S{}, S{S{}}},
		M{"a": M{"b": nil}},
		A{{A{}}, nil},
	)

	// --- A struct key with nil pointers to a slice and a map ---
	genMapKeys(dir, "map_pointer_field_key", map[PK]int{{N: 1}: 1, {N: 2}: 2})

	// --- Struct types that share a bare name: pygob decodes, re-encodes,
	// and Go reads each value back as the type it wrote ---
	const sameNameTests = "tests/test_same_name.py"
	genTypedStream(dir, "samename", sameNameTests, SameName{A: a.Point{X: 7}, B: b.Point{Name: "seven"}})
	genTypedStream(dir, "samepair", sameNameTests, SamePair{A: a.Pair{X: 1, Y: 2}, B: b.Pair{Y: 3, X: 4}})
	genTypedStream(dir, "samename_iface", sameNameTests, Box{V: a.Point{X: 7}}, Box{V: b.Point{Name: "seven"}})
	genTypedStream(dir, "samename_stream", sameNameTests, a.Point{X: 7}, b.Point{Name: "seven"})
	genTypedStream(dir, "sameshape", sameNameTests,
		SameShape{A: a.Same{X: 1}, B: b.Same{X: 2}, M: map[a.Same]b.Same{{X: 3}: {X: 4}}},
		Box{V: a.Same{X: 5}}, Box{V: b.Same{X: 6}})

	// --- Empty and nil collections in struct fields: the sidecar says
	// which of them Go reads back as nil ---
	var mapsBuf bytes.Buffer
	must(gob.NewEncoder(&mapsBuf).Encode(Maps{E: map[string]int{}, S: []int{}, X: 1}))
	var maps Maps
	must(gob.NewDecoder(bytes.NewReader(mapsBuf.Bytes())).Decode(&maps))
	write(dir, "struct_empty_collections", mapsBuf.Bytes(),
		J{"type": "custom", "checked_by": "tests/test_omitted_fields.py", "value": mapsView(maps)})

	// --- Nil interfaces where re-encoding must infer an interface type:
	// first in a top-level []any, a map value, and a top-level nil any ---
	const nilTests = "tests/test_interfaces.py"
	genTypedStream(dir, "top_any_slice_nil_first", nilTests, []interface{}{nil, 1, "a"})
	nilValue := map[string]interface{}{"a": nil, "b": 1}
	var nilValueOut map[string]interface{}
	must(gob.NewDecoder(bytes.NewReader(sortedMapStream(nilValue))).Decode(&nilValueOut))
	genMap(dir, "top_any_map_nil_value", nilValue, J{
		"type": "custom", "checked_by": nilTests,
		"values": []interface{}{typedTree(reflect.ValueOf(&nilValueOut).Elem())},
	})
	var nilAny interface{}
	gen(dir, "top_nil_interface",
		func(e *gob.Encoder) { must(e.Encode(&nilAny)) },
		J{"type": "custom", "checked_by": nilTests, "values": []interface{}{nil}})

	// --- Struct keys holding pointers to a slice and a map that are not
	// nil: decoded to a tuple and a FrozenMap. Then two keys whose pointers
	// differ but point at equal values: distinct in Go, which compares the
	// pointers, and equal in Python, which compares what they hold ---
	ints, counts := []int{1, 2}, map[string]int{"a": 1}
	pointerKeys := map[PK]int{{N: 1, S: &ints, M: &counts}: 5, {N: 2}: 6}
	write(dir, "map_pointer_field_key_set", sortedMapStream(pointerKeys), J{
		"type": "custom", "checked_by": "tests/test_map_keys.py", "entries": pkEntries(pointerKeys),
	})
	one, other := []int{1}, []int{1}
	samePointees := map[PK]int{{N: 1, S: &one}: 7, {N: 1, S: &other}: 7}
	write(dir, "map_pointer_field_key_equal", encodeOne(samePointees), J{
		"type": "custom", "checked_by": "tests/test_map_keys.py", "entries": len(samePointees),
	})

	// --- Map keys distinct in Go that collapse as datetimes: written by a
	// fresh process, since this one sends time.Time unnamed by now ---
	self, err := os.Executable()
	must(err)
	timeKeysData, err := exec.Command(self, "timekeys").Output()
	must(err)
	var decodedTimeKeys map[KeyT]int
	must(gob.NewDecoder(bytes.NewReader(timeKeysData)).Decode(&decodedTimeKeys))
	write(dir, "map_time_struct_keys", timeKeysData, J{
		"type": "custom", "checked_by": "tests/test_map_keys.py",
		"value": tree(reflect.ValueOf(decodedTimeKeys)),
	})

	fmt.Println("Done generating test data.")
}

// genWide300 writes make([]Wide300, n), all zero, as a fresh process encodes
// it: this program runs itself to do it, because type ids are process-wide
// and this one has used many by now. In a fresh process Wide300 is type 64
// and []Wide300 type 65, and the stream is three messages:
//
//	the []Wide300 definition, a 13-byte body;
//	the Wide300 definition, a 2,612-byte body;
//	the value: type id (2 bytes), singleton marker (1), count (3), then one
//	0 byte per element: n + 6 bytes.
//
// The zero-value budget starts at 1,048,576 slots and earns 64 per byte of
// message body (length prefixes not counted), and each Wide300 spends 300.
// So n decodes when 300n <= 1,048,576 + 64(13 + 2,612 + n + 6), that is
// 236n <= 1,048,576 + 64 * 2,631 = 1,216,960, or n <= 5,156.6:
//
//	n = 5,156 decodes:  300 * 5,156 = 1,546,800 <= 1,546,944 earned;
//	n = 5,157 does not: 300 * 5,157 = 1,547,100 >  1,547,008 earned.
//
// gobts and gobdotnet decode the same two streams with the same results.
func genWide300(dir, name string, n int) {
	self, err := os.Executable()
	must(err)
	data, err := exec.Command(self, "wide300", strconv.Itoa(n)).Output()
	must(err)
	write(dir, name, data, J{"type": "custom", "checked_by": "tests/test_error_handling.py", "count": n})
}

// genFresh writes the fixture freshValues(name), each value encoded as a
// top-level interface value (Encode(&x), x of type any) by a fresh process:
// this program runs itself to do it, so type ids, and the names gob sends,
// are those of a Go program that sends these values first. (gob caches type
// names process-wide: once this process has sent time.Time through a
// pointer or a map, it sends it unnamed everywhere.) The sidecar holds what
// encoding/gob decodes into an any, rendered by typedTree, as go_verify's
// any_stream renders it.
func genFresh(dir, name string) {
	self, err := os.Executable()
	must(err)
	data, err := exec.Command(self, "fresh", name).Output()
	must(err)
	registerFresh()
	dec := gob.NewDecoder(bytes.NewReader(data))
	values := []interface{}{}
	for range freshValues(name) {
		var v interface{}
		if err := dec.Decode(&v); err != nil {
			log.Fatalf("%s: decoding value %d: %v", name, len(values), err)
		}
		values = append(values, typedTree(reflect.ValueOf(&v).Elem()))
	}
	var extra interface{}
	if err := dec.Decode(&extra); err != io.EOF {
		log.Fatalf("%s: want io.EOF after the last value, got %v", name, err)
	}
	write(dir, name, data, J{"type": "custom", "checked_by": "tests/test_wrap_interfaces.py", "values": values})
}

// quotedKeys returns m with each key quoted by %q, so JSON can carry keys
// that are not valid UTF-8 (encoding/json would replace their bytes).
func quotedKeys(m map[string]int) map[string]int {
	out := make(map[string]int, len(m))
	for k, v := range m {
		out[fmt.Sprintf("%q", k)] = v
	}
	return out
}

// typedKeys returns m with each key rendered as "%T %#v", so a nil key and
// the type of every other key show; go_verify renders map_any_int the same.
func typedKeys(m map[interface{}]int) map[string]int {
	out := make(map[string]int, len(m))
	for k, v := range m {
		out[fmt.Sprintf("%T %#v", k, k)] = v
	}
	return out
}

// genMapKeys writes a fixture holding the map m alone, its entries sorted.
// Its sidecar holds what encoding/gob decodes from it, rendered by tree
// (map keys by fmt.Sprint), which go_verify renders the same way.
func genMapKeys(dir, name string, m interface{}) {
	data := sortedMapStream(m)
	p := reflect.New(reflect.TypeOf(m))
	if err := gob.NewDecoder(bytes.NewReader(data)).Decode(p.Interface()); err != nil {
		log.Fatalf("%s: %v", name, err)
	}
	write(dir, name, data, J{"type": "custom", "checked_by": "tests/test_map_keys.py", "value": tree(p.Elem())})
}

// genEvents writes a stream of Event values. Its sidecar holds what
// encoding/gob decodes from the stream, rendered by eventView, which
// tests/go_verify shares; the Python tests check pygob's values themselves.
func genEvents(dir, name string, events ...Event) {
	data := encodeAll(events)
	dec := gob.NewDecoder(bytes.NewReader(data))
	views := make([]interface{}, len(events))
	for i := range events {
		var e Event
		if err := dec.Decode(&e); err != nil {
			log.Fatalf("%s: decoding value %d: %v", name, i, err)
		}
		views[i] = eventView(e)
	}
	write(dir, name, data, J{"type": "custom", "checked_by": "tests/test_marshalers.py", "values": views})
}

// eventView renders an Event as JSON-ready data: the instant, its zone
// offset in seconds, whether its location is UTC, and the UUID.
func eventView(e Event) J {
	_, offset := e.At.Zone()
	return J{
		"unix":   e.At.Unix(),
		"nsec":   e.At.Nanosecond(),
		"offset": offset,
		"utc":    e.At.Location() == time.UTC,
		"id":     e.ID.String(),
	}
}

// encodeAll encodes each of values in turn with one encoder.
func encodeAll[T any](values []T) []byte {
	var buf bytes.Buffer
	enc := gob.NewEncoder(&buf)
	for _, v := range values {
		must(enc.Encode(v))
	}
	return buf.Bytes()
}

// genMap writes a fixture holding the map m alone, with its entries in key
// order (see sortedMapStream).
func genMap(dir, name string, m interface{}, sidecar interface{}) {
	write(dir, name, sortedMapStream(m), sidecar)
}

// sortedMapStream encodes the map m alone in a stream, with its entries
// sorted by key. gob writes map entries in Go's randomized iteration order and
// offers no way to sort them, so encode until an attempt comes out sorted.
// An entry's bytes are what a fresh encoder writes for a one-entry map
// holding it, so an attempt is sorted when its map holds those entries in
// key order. Keys sort by their %#v rendering, which is enough to fix an
// order.
func sortedMapStream(m interface{}) []byte {
	mv := reflect.ValueOf(m)
	keys := mv.MapKeys()
	sort.Slice(keys, func(i, j int) bool {
		a, b := keys[i].Interface(), keys[j].Interface()
		if ka, kb := fmt.Sprintf("%#v", a), fmt.Sprintf("%#v", b); ka != kb {
			return ka < kb
		}
		return fmt.Sprintf("%T", a) < fmt.Sprintf("%T", b) // int(1) and int64(1)
	})
	var want []byte
	for _, k := range keys {
		one := reflect.MakeMapWithSize(mv.Type(), 1)
		one.SetMapIndex(k, mv.MapIndex(k))
		want = append(want, mapEntries(encodeOne(one.Interface()))...)
	}
	for attempt := 0; attempt < 1000; attempt++ {
		data := encodeOne(m)
		if bytes.Equal(mapEntries(data), want) {
			return data
		}
	}
	log.Fatalf("no sorted encoding of %T in 1000 attempts", m)
	return nil
}

// encodeOne encodes v alone in a fresh stream.
func encodeOne(v interface{}) []byte {
	var buf bytes.Buffer
	must(gob.NewEncoder(&buf).Encode(v))
	return buf.Bytes()
}

// mapEntries returns the entries of the top-level map in stream data: the
// last message, after its type id, the singleton field delta and the count.
func mapEntries(data []byte) []byte {
	var last []byte
	for len(data) > 0 {
		n, w := gobUint(data)
		last, data = data[w:w+int(n)], data[w+int(n):]
	}
	for i := 0; i < 3; i++ {
		_, w := gobUint(last)
		last = last[w:]
	}
	return last
}

// gobUint decodes one gob unsigned integer and returns it with its width.
func gobUint(b []byte) (uint64, int) {
	if b[0] < 0x80 {
		return uint64(b[0]), 1
	}
	n := int(-int8(b[0]))
	var u uint64
	for _, c := range b[1 : 1+n] {
		u = u<<8 | uint64(c)
	}
	return u, 1 + n
}

// genStream encodes vals to one stream with one encoder and writes the .gob
// file and a "stream" sidecar. The sidecar holds what encoding/gob decodes
// from the stream, rendered by tree, so the Python tests compare pygob with
// the standard library rather than with the values that went in.
func genStream(dir, name string, vals ...interface{}) {
	var buf bytes.Buffer
	enc := gob.NewEncoder(&buf)
	for _, v := range vals {
		must(enc.Encode(v))
	}

	dec := gob.NewDecoder(bytes.NewReader(buf.Bytes()))
	decoded := make([]interface{}, len(vals))
	for i, v := range vals {
		p := reflect.New(reflect.TypeOf(v))
		if err := dec.Decode(p.Interface()); err != nil {
			log.Fatalf("%s: decoding value %d: %v", name, i, err)
		}
		decoded[i] = tree(p.Elem())
	}
	var extra interface{}
	if err := dec.Decode(&extra); err != io.EOF {
		log.Fatalf("%s: want io.EOF after the last value, got %v", name, err)
	}

	gen(dir, name,
		func(e *gob.Encoder) {
			for _, v := range vals {
				must(e.Encode(v))
			}
		},
		J{"type": "stream", "values": decoded})
}

// genTypedStream is genStream for a fixture its own tests check: the
// sidecar holds what encoding/gob decodes, rendered by typedTree, so each
// interface value shows which Go type it decoded to.
func genTypedStream(dir, name, checkedBy string, vals ...interface{}) {
	var buf bytes.Buffer
	enc := gob.NewEncoder(&buf)
	for _, v := range vals {
		must(enc.Encode(v))
	}
	dec := gob.NewDecoder(bytes.NewReader(buf.Bytes()))
	decoded := make([]interface{}, len(vals))
	for i, v := range vals {
		p := reflect.New(reflect.TypeOf(v))
		if err := dec.Decode(p.Interface()); err != nil {
			log.Fatalf("%s: decoding value %d: %v", name, i, err)
		}
		decoded[i] = typedTree(p.Elem())
	}
	var extra interface{}
	if err := dec.Decode(&extra); err != io.EOF {
		log.Fatalf("%s: want io.EOF after the last value, got %v", name, err)
	}
	write(dir, name, buf.Bytes(), J{"type": "custom", "checked_by": checkedBy, "values": decoded})
}

// tree renders a decoded value as JSON-ready data: a struct becomes an object
// of its fields plus "$type", its type name; an interface or pointer becomes
// what it holds (null if nil); map keys become strings.
func tree(v reflect.Value) interface{} {
	switch v.Kind() {
	case reflect.Interface, reflect.Pointer:
		if v.IsNil() {
			return nil
		}
		return tree(v.Elem())
	case reflect.Struct:
		m := J{"$type": v.Type().Name()}
		for i := 0; i < v.NumField(); i++ {
			m[v.Type().Field(i).Name] = tree(v.Field(i))
		}
		return m
	case reflect.Slice, reflect.Array:
		out := make([]interface{}, v.Len())
		for i := range out {
			out[i] = tree(v.Index(i))
		}
		return out
	case reflect.Map:
		m := J{}
		iter := v.MapRange()
		for iter.Next() {
			m[fmt.Sprint(iter.Key().Interface())] = tree(iter.Value())
		}
		return m
	default:
		return v.Interface()
	}
}

// typedTree renders v as tree does, except that a non-nil interface becomes
// {"$T": its dynamic type, "v": its value}, so the sidecar shows which Go
// type each interface value decoded to. It matches typedTree in go_verify.
func typedTree(v reflect.Value) interface{} {
	switch v.Kind() {
	case reflect.Interface:
		if v.IsNil() {
			return nil
		}
		return J{"$T": v.Elem().Type().String(), "v": typedTree(v.Elem())}
	case reflect.Pointer:
		if v.IsNil() {
			return nil
		}
		return typedTree(v.Elem())
	case reflect.Struct:
		if v.Type().PkgPath() != "main" {
			return v.Interface() // time.Time: its own JSON
		}
		m := J{"$type": v.Type().Name()}
		for i := 0; i < v.NumField(); i++ {
			m[v.Type().Field(i).Name] = typedTree(v.Field(i))
		}
		return m
	case reflect.Slice, reflect.Array:
		out := make([]interface{}, v.Len())
		for i := range out {
			out[i] = typedTree(v.Index(i))
		}
		return out
	case reflect.Map:
		m := J{}
		iter := v.MapRange()
		for iter.Next() {
			m[fmt.Sprint(iter.Key().Interface())] = typedTree(iter.Value())
		}
		return m
	default:
		return v.Interface()
	}
}

// gen encodes a single gob value and writes both the .gob and .json sidecar.
func gen(dir, name string, encode func(*gob.Encoder), sidecar interface{}) {
	var buf bytes.Buffer
	enc := gob.NewEncoder(&buf)
	encode(enc)
	write(dir, name, buf.Bytes(), sidecar)
}

// write writes a fixture: the gob stream data and its .json sidecar.
func write(dir, name string, data []byte, sidecar interface{}) {
	gobPath := filepath.Join(dir, name+".gob")
	if err := os.WriteFile(gobPath, data, 0644); err != nil {
		log.Fatalf("write %s: %v", gobPath, err)
	}

	jsonBytes, err := json.MarshalIndent(sidecar, "", "  ")
	if err != nil {
		log.Fatalf("marshal json for %s: %v", name, err)
	}
	jsonPath := filepath.Join(dir, name+".json")
	if err := os.WriteFile(jsonPath, jsonBytes, 0644); err != nil {
		log.Fatalf("write %s: %v", jsonPath, err)
	}

	fmt.Printf("  wrote %s (.gob + .json)\n", name)
}

// genMulti is like gen but writes multiple gob values with a shared encoder,
// and the JSON sidecar is an array of per-message expected values.
func genMulti(dir, name string, encode func(*gob.Encoder), sidecar interface{}) {
	gen(dir, name, encode, sidecar)
}

func must(err error) {
	if err != nil {
		log.Fatalf("gob encode: %v", err)
	}
}
