// The series of a device's timeline, per category, and the look of each
// part of time.  One colour per thing, always solid; how certain it is
// shows as how strong the colour is:
//   measured  full colour (a price: paid)
//   plan      a lighter tint (a price: day-ahead)
//   outlook   the lightest tint (a price: estimated)
// Power is a line in the short view (5- and 15-minute steps) and bars in the
// mid view (per hour, the outlook's bars as wide as its steps) and in the
// long view (per day).  Every value comes on its segment's steps
// (server/timeline.py); a series only picks its column.
// One module per kind of series; this index is what the rest of the UI imports.
export * from './primitives'
export * from './device'
export * from './price'
export * from './group'
export * from './house'
