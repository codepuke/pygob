// Package main is a Go gob decoder used for Python→Go cross-validation tests.
// It reads gob bytes from stdin, decodes into the named test case's type, and
// writes a JSON result to stdout.
//
// Usage: go -C tests run ./go_verify <test_name>
// Example: go -C tests run ./go_verify struct_simple < tests/testdata/struct_simple.gob
package main

import (
	"bytes"
	"encoding/gob"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"reflect"
	"sort"
	"time"

	"github.com/google/uuid"

	"github.com/codepuke/pygob/tests/samename/a"
	"github.com/codepuke/pygob/tests/samename/b"
)

// --- Struct types (must match generate_testdata.go exactly) ---

// Point is a simple two-field struct.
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

// Container holds an interface{} field.
type Container struct {
	Name  string
	Value interface{}
}

// HasUUID wraps a uuid.UUID field to test BinaryMarshaler encoding.
type HasUUID struct {
	ID uuid.UUID
}

// EventDuration has a time.Duration field to test GOB_DURATION encoding.
type EventDuration struct {
	Name    string
	Timeout time.Duration
}

// --- Types for nested interface values (as in generate_testdata.go) ---

// Leaf is the innermost concrete value.
type Leaf struct{ X int }

// Inner holds an interface inside an interface value.
type Inner struct{ J interface{} }

// Outer is the top-level value: an interface field followed by another field.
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

// Event holds two marshaler fields: time.Time is a GobEncoder and uuid.UUID
// a BinaryMarshaler (as in generate_testdata.go).
type Event struct {
	At time.Time
	ID uuid.UUID
}

// eventView renders an Event as JSON-ready data: the instant, its zone
// offset in seconds, whether its location is UTC, and the UUID. It matches
// eventView in generate_testdata.go.
func eventView(e Event) map[string]interface{} {
	_, offset := e.At.Zone()
	return map[string]interface{}{
		"unix":   e.At.Unix(),
		"nsec":   e.At.Nanosecond(),
		"offset": offset,
		"utc":    e.At.Location() == time.UTC,
		"id":     e.ID.String(),
	}
}

// Span holds a struct and an array; it is used as a map key (as in
// generate_testdata.go).
type Span struct {
	From  Point
	Steps [2]int
}

// PtrPoint is registered as a pointer, gob.Register(&PtrPoint{}) (as in
// generate_testdata.go), so its interface name is "*main.PtrPoint".
type PtrPoint struct {
	X int
	Y int
}

// PA and VA hold an array through a pointer and as a value (as in
// generate_testdata.go).
type PA struct {
	A *[3]int
	B int
}

// VA holds the array itself.
type VA struct {
	A [3]int
	B int
}

// PK is a map key with pointers to a slice and a map.
type PK struct {
	N int
	S *[]int
	M *map[string]int
}

// --- Recursive types ---

// Node is a linked list through a pointer (as in generate_testdata.go).
type Node struct {
	V    int
	Next *Node
}

// Tree recurses through a slice of itself (as in generate_testdata.go).
type Tree struct {
	Name string
	Kids []Tree
}

// S, M and A contain themselves with no struct in between (as in
// generate_testdata.go).
type S []S

// M is a map of itself.
type M map[string]M

// A is an array of slices of itself.
type A [2][]A

// Cycles holds an S, an M and an A.
type Cycles struct {
	S S
	M M
	A A
}

// Celsius is a named basic type, registered as "main.Celsius" (as in
// generate_testdata.go).
type Celsius float64

// Ping and Pong refer to each other.
type Ping struct {
	N    int
	Pong *Pong
}

// Pong is Ping's other half.
type Pong struct {
	N    int
	Ping *Ping
}

// Maps holds an empty map, a nil map, an empty slice and a nil slice (as in
// generate_testdata.go).
type Maps struct {
	E map[string]int
	N map[string]int
	S []int
	T []int
	X int
}

// mapsView renders a Maps as JSON-ready data: which of its collections are
// nil, and X. It matches mapsView in generate_testdata.go.
func mapsView(m Maps) map[string]interface{} {
	return map[string]interface{}{"E_nil": m.E == nil, "N_nil": m.N == nil, "S_nil": m.S == nil, "T_nil": m.T == nil, "X": m.X}
}

// pkEntries renders a map[PK]int as JSON-ready data: its entries, each the
// key rendered by tree and the value, in order of the key's N. It matches
// pkEntries in generate_testdata.go.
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

// KeyT is a map key holding a time.Time (as in generate_testdata.go).
type KeyT struct {
	N int
	T time.Time
}

// --- Struct types that share a bare name (as in generate_testdata.go) ---

// SameName holds two types named Point, of different shapes.
type SameName struct {
	A a.Point
	B b.Point
}

// SamePair holds two types named Pair, with the same fields in another order.
type SamePair struct {
	A a.Pair
	B b.Pair
}

// Box holds an interface.
type Box struct{ V interface{} }

// SameShape holds two types named Same with one definition.
type SameShape struct {
	A a.Same
	B b.Same
	M map[a.Same]b.Same
}

// PointMap reaches Point twice in one field's type, so its key and value
// must arrive under one type ID: Go refuses a local type that one field
// reaches through two.
type PointMap struct {
	M map[Point]Point
}

// TwoNodes holds two linked lists.
type TwoNodes struct {
	A *Node
	B *Node
}

// tree renders a decoded value as JSON-ready data: a struct becomes an object
// of its fields plus "$type", its type name; an interface or pointer becomes
// what it holds (null if nil); map keys become strings. It matches tree in
// generate_testdata.go and in tests/conftest.py.
func tree(v reflect.Value) interface{} {
	switch v.Kind() {
	case reflect.Interface, reflect.Pointer:
		if v.IsNil() {
			return nil
		}
		return tree(v.Elem())
	case reflect.Struct:
		m := map[string]interface{}{"$type": v.Type().Name()}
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
		m := map[string]interface{}{}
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
// {"$T": its dynamic type, "v": its value}, so a test can check which Go type
// a decoded interface holds (tree renders int and int64 alike).
func typedTree(v reflect.Value) interface{} {
	switch v.Kind() {
	case reflect.Interface:
		if v.IsNil() {
			return nil
		}
		return map[string]interface{}{"$T": v.Elem().Type().String(), "v": typedTree(v.Elem())}
	case reflect.Pointer:
		if v.IsNil() {
			return nil
		}
		return typedTree(v.Elem())
	case reflect.Struct:
		if v.Type().PkgPath() != "main" {
			return v.Interface() // time.Time: its own JSON
		}
		m := map[string]interface{}{"$type": v.Type().Name()}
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
		m := map[string]interface{}{}
		iter := v.MapRange()
		for iter.Next() {
			m[fmt.Sprint(iter.Key().Interface())] = typedTree(iter.Value())
		}
		return m
	default:
		return v.Interface()
	}
}

// --- Result type ---

type result struct {
	Ok    bool        `json:"ok"`
	Value interface{} `json:"value,omitempty"`
	Error string      `json:"error,omitempty"`
}

func writeOK(value interface{}) {
	enc := json.NewEncoder(os.Stdout)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(result{Ok: true, Value: value})
}

func writeErr(msg string) {
	_ = json.NewEncoder(os.Stdout).Encode(result{Ok: false, Error: msg})
}

// decode is a generic helper that decodes gob bytes into a value of type T.
func decode[T any](data []byte) (T, error) {
	var v T
	return v, gob.NewDecoder(bytes.NewReader(data)).Decode(&v)
}

// decodeOne decodes one T from data and writes it rendered by tree.
func decodeOne[T any](data []byte) {
	v, err := decode[T](data)
	if err != nil {
		writeErr(err.Error())
		return
	}
	writeOK(tree(reflect.ValueOf(v)))
}

// decodeStream decodes every value in data as a T, up to a clean io.EOF, and
// writes them rendered by tree.
func decodeStream[T any](data []byte) {
	decodeStreamWith[T](data, tree)
}

// decodeStreamWith is decodeStream with the renderer given.
func decodeStreamWith[T any](data []byte, render func(reflect.Value) interface{}) {
	dec := gob.NewDecoder(bytes.NewReader(data))
	values := []interface{}{}
	for {
		var v T
		err := dec.Decode(&v)
		if err == io.EOF {
			break
		}
		if err != nil {
			writeErr(fmt.Sprintf("decode value %d: %v", len(values), err))
			return
		}
		values = append(values, render(reflect.ValueOf(&v).Elem()))
	}
	writeOK(values)
}

// decodeSeq decodes one value into each of ptrs in turn, then expects a
// clean io.EOF, and writes the values rendered by tree.
func decodeSeq(data []byte, ptrs ...interface{}) {
	decodeSeqWith(data, tree, ptrs...)
}

// decodeSeqWith is decodeSeq with the renderer given.
func decodeSeqWith(data []byte, render func(reflect.Value) interface{}, ptrs ...interface{}) {
	dec := gob.NewDecoder(bytes.NewReader(data))
	values := []interface{}{}
	for i, p := range ptrs {
		if err := dec.Decode(p); err != nil {
			writeErr(fmt.Sprintf("decode value %d: %v", i, err))
			return
		}
		values = append(values, render(reflect.ValueOf(p)))
	}
	var extra interface{}
	if err := dec.Decode(&extra); err != io.EOF {
		writeErr(fmt.Sprintf("want io.EOF after %d values, got %v", len(ptrs), err))
		return
	}
	writeOK(values)
}

func run(testName string, data []byte) {
	switch testName {

	// --- Scalars: bool ---
	case "scalar_bool_true", "scalar_bool_false":
		v, err := decode[bool](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Scalars: signed int ---
	case "scalar_int_zero", "scalar_int_positive", "scalar_int_negative", "scalar_int_large":
		v, err := decode[int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Scalars: unsigned int ---
	case "scalar_uint", "scalar_uint_large":
		v, err := decode[uint](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		// Emit as uint64 so json.Marshal doesn't truncate large values.
		writeOK(uint64(v))

	// --- Scalars: float ---
	case "scalar_float", "scalar_float_zero", "scalar_float_negative":
		v, err := decode[float64](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Scalars: complex ---
	case "scalar_complex":
		v, err := decode[complex128](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		// encoding/json doesn't handle complex128; split into real/imag.
		writeOK(map[string]float64{"real": real(v), "imag": imag(v)})

	// --- Scalars: string ---
	case "scalar_string", "scalar_string_empty":
		v, err := decode[string](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Scalars: bytes ---
	case "scalar_bytes":
		v, err := decode[[]byte](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Structs ---
	case "struct_simple":
		v, err := decode[Point](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	case "struct_mixed":
		v, err := decode[MixedStruct](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	case "struct_nested":
		v, err := decode[NestedStruct](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	case "struct_zero_fields":
		v, err := decode[PartialStruct](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Slices ---
	case "slice_int", "slice_empty":
		v, err := decode[[]int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		if v == nil {
			v = []int{}
		}
		writeOK(v)

	case "slice_string":
		v, err := decode[[]string](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		if v == nil {
			v = []string{}
		}
		writeOK(v)

	// --- Arrays ---
	case "array_int":
		v, err := decode[[3]int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// --- Maps ---
	case "map_string_int", "map_empty":
		v, err := decode[map[string]int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		if v == nil {
			v = map[string]int{}
		}
		writeOK(v)

	case "map_int_string":
		v, err := decode[map[int]string](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		// JSON object keys must be strings; convert int keys explicitly.
		out := make(map[string]string, len(v))
		for k, val := range v {
			out[fmt.Sprintf("%d", k)] = val
		}
		writeOK(out)

	// --- Nested composites ---
	case "nested_slice_of_structs":
		v, err := decode[[]Point](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		if v == nil {
			v = []Point{}
		}
		writeOK(v)

	case "nested_map_of_structs":
		v, err := decode[map[string]Point](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		if v == nil {
			v = map[string]Point{}
		}
		writeOK(v)

	// --- Interface value ---
	case "interface_value":
		v, err := decode[Container](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v)

	// Every Container value in the stream, rendered by typedTree, so each
	// interface value shows the Go type it decoded to.
	case "container_stream":
		decodeStreamWith[Container](data, typedTree)

	// Every top-level interface value in the stream (Go's Encode(&x) with x
	// of type any), rendered by typedTree.
	case "any_stream":
		decodeStreamWith[interface{}](data, typedTree)

	// Every []any in the stream, rendered by typedTree, so each element
	// shows the Go type its registered name resolved to.
	case "any_slice_stream":
		decodeStreamWith[[]interface{}](data, typedTree)

	// Every map[string]any in the stream, rendered by typedTree.
	case "map_string_any_stream":
		decodeStreamWith[map[string]interface{}](data, typedTree)

	// --- Multi-message stream ---
	// Two Point values encoded with a shared Encoder (type def sent once).
	case "multi_message":
		dec := gob.NewDecoder(bytes.NewReader(data))
		var v1, v2 Point
		if err := dec.Decode(&v1); err != nil {
			writeErr(fmt.Sprintf("decode first message: %v", err))
			return
		}
		if err := dec.Decode(&v2); err != nil {
			writeErr(fmt.Sprintf("decode second message: %v", err))
			return
		}
		writeOK([]interface{}{v1, v2})

	// --- Nested interface values ---
	// Every Outer value in the stream, rendered by tree, up to a clean io.EOF.
	case "outer_stream":
		decodeStream[Outer](data)

	// --- Recursive types: every value in the stream, rendered by tree ---
	case "node_stream":
		decodeStream[Node](data)

	case "tree_stream":
		decodeStream[Tree](data)

	case "ping_stream":
		decodeStream[Ping](data)

	// --- Collections that contain themselves: a Cycles, then an S, an M
	// and an A at the top level, rendered by tree ---
	case "recursive_collections_stream":
		decodeSeq(data, new(Cycles), new(S), new(M), new(A))

	// --- Absent arrays: a PA, a PA and a VA, rendered by tree, so a nil
	// *[3]int shows as null and a sent array as its elements ---
	case "array_absent_stream":
		decodeSeq(data, new(PA), new(PA), new(VA))

	// --- Struct types that share a bare name, rendered by typedTree, as
	// generate_testdata.go renders the fixtures ---
	case "samename":
		decodeSeqWith(data, typedTree, new(SameName))

	case "samepair":
		decodeSeqWith(data, typedTree, new(SamePair))

	case "samename_iface":
		decodeSeqWith(data, typedTree, new(Box), new(Box))

	case "samename_stream":
		decodeSeqWith(data, typedTree, new(a.Point), new(b.Point))

	case "sameshape":
		decodeSeqWith(data, typedTree, new(SameShape), new(Box), new(Box))

	// --- Empty and nil collections: which fields Go reads as nil ---
	case "struct_empty_collections":
		v, err := decode[Maps](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(mapsView(v))

	case "point_map":
		decodeSeq(data, new(PointMap))

	case "two_nodes":
		decodeSeq(data, new(TwoNodes))

	// A map[string]int with its keys quoted by %q, so keys that are not
	// valid UTF-8 survive JSON (encoding/json would replace their bytes).
	case "map_string_int_quoted":
		v, err := decode[map[string]int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		out := make(map[string]int, len(v))
		for k, n := range v {
			out[fmt.Sprintf("%q", k)] = n
		}
		writeOK(out)

	// A map[interface{}]int with each key rendered as "%T %#v", so a nil key
	// and each key's type show (as in generate_testdata.go).
	case "map_any_int":
		v, err := decode[map[interface{}]int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		out := make(map[string]int, len(v))
		for k, n := range v {
			out[fmt.Sprintf("%T %#v", k, k)] = n
		}
		writeOK(out)

	// --- Composite map keys, rendered by tree (keys by fmt.Sprint) ---
	case "map_struct_key":
		decodeOne[map[Point]int](data)

	case "map_unnamed_struct_key":
		decodeOne[map[Span]string](data)

	case "map_array_key":
		decodeOne[map[[2]int]string](data)

	case "map_uuid_key":
		decodeOne[map[uuid.UUID]int](data)

	case "map_time_key":
		decodeOne[map[time.Time]int](data)

	case "map_interface_key":
		decodeOne[map[interface{}]int](data)

	case "map_pointer_field_key":
		decodeOne[map[PK]int](data)

	// A map[PK]int whose keys' pointers may be set, rendered by pkEntries.
	case "map_pointer_field_key_set":
		v, err := decode[map[PK]int](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(pkEntries(v))

	case "map_time_struct_keys":
		decodeOne[map[KeyT]int](data)

	// --- Marshaler fields: every Event in the stream, rendered by eventView ---
	case "event_stream":
		dec := gob.NewDecoder(bytes.NewReader(data))
		views := []interface{}{}
		for {
			var e Event
			err := dec.Decode(&e)
			if err == io.EOF {
				break
			}
			if err != nil {
				writeErr(fmt.Sprintf("decode value %d: %v", len(views), err))
				return
			}
			views = append(views, eventView(e))
		}
		writeOK(views)

	// --- BinaryMarshaler: time.Time ---
	case "scalar_time":
		v, err := decode[time.Time](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(map[string]interface{}{
			"unix": v.Unix(),
			"utc":  v.UTC().Format(time.RFC3339),
		})

	// --- BinaryMarshaler: uuid.UUID ---
	case "scalar_uuid":
		v, err := decode[uuid.UUID](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(v.String())

	case "struct_with_uuid":
		v, err := decode[HasUUID](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(map[string]string{"ID": v.ID.String()})

	// --- time.Duration field ---
	case "struct_duration":
		v, err := decode[EventDuration](data)
		if err != nil {
			writeErr(err.Error())
			return
		}
		writeOK(map[string]interface{}{
			"Name":    v.Name,
			"Timeout": int64(v.Timeout),
		})

	default:
		writeErr(fmt.Sprintf("unknown test case: %q", testName))
	}
}

func main() {
	// Register concrete types that may appear inside interface{} fields.
	gob.Register(Point{})
	gob.Register(Leaf{})
	gob.Register(Inner{})
	gob.Register(L1{})
	gob.Register(L2{})
	gob.Register(L3{})
	gob.Register(Bag{})
	gob.Register(Span{})
	gob.Register(Container{})
	gob.Register(&PtrPoint{})
	// Go registers the basic types and slices of them itself, but not maps
	// or other composites: a reader must register those it expects.
	gob.Register(map[string]int{})
	gob.Register([]interface{}{})
	// The interface_wrapped values (as in generate_testdata.go's registerFresh).
	gob.Register(Celsius(0))
	gob.Register(time.Time{})
	gob.Register(map[string]interface{}{})
	gob.Register(S{})
	gob.Register(M{})
	gob.Register(A{})
	// The struct types that share a bare name (as in generate_testdata.go).
	gob.RegisterName("a.Point", a.Point{})
	gob.RegisterName("b.Point", b.Point{})
	gob.RegisterName("a.Same", a.Same{})
	gob.RegisterName("b.Same", b.Same{})

	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: go_verify <test_name>")
		os.Exit(1)
	}

	data, err := io.ReadAll(os.Stdin)
	if err != nil {
		writeErr(fmt.Sprintf("read stdin: %v", err))
		return
	}

	run(os.Args[1], data)
}
