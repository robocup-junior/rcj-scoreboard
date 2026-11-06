/* Shift-click range selection on the calendar (P-C21). Pure: no DOM, so it is unit-tested with node.
 *
 * An item is laid out as {key, pos, start, end}: pos is its column in display order (days side by
 * side in the whole-event view, in each day the Events lane first, then the tables), start and end
 * its minutes. rangeBetween(a, b, items) is every item whose column lies between the two
 * items' columns and whose time overlaps the union of the two items' spans. It never clears. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.CalendarRange = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  function rangeBetween(a, b, items) {
    const c0 = Math.min(a.pos, b.pos), c1 = Math.max(a.pos, b.pos);
    const t0 = Math.min(a.start, b.start), t1 = Math.max(a.end, b.end);
    return items.filter((i) => i.pos >= c0 && i.pos <= c1 && i.start < t1 && i.end > t0).map((i) => i.key);
  }
  /* The column of an item: days.indexOf(day) * (tables + 1) + (0 for the Events lane, else 1 + the table's index). */
  function position(dayIndex, tableIndex, tableCount) {
    return dayIndex * (tableCount + 1) + (tableIndex < 0 ? 0 : tableIndex + 1);
  }
  return { rangeBetween, position };
});
