/*
 * The route of a Rescue Line map: the line walked from the start tile, passage by passage.
 *
 * The browser twin of rescue/maps/line_route.py (read its docstring for what a passage is and when
 * the walk ends). Both give the same answer on rescue/tests/fixtures/line_route.json. The live
 * map editor draws the route and its problems from this; the server works it out again when the
 * map is read.
 * Browser: window.LineRoute. Node: require.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.LineRoute = factory();
})(this, function () {
    var SIDES = ['north', 'east', 'south', 'west'];
    var STEP = {north: [0, -1], east: [1, 0], south: [0, 1], west: [-1, 0]};
    var CHECKPOINT = 'checkpoint';
    var GOAL_IMAGES = ['exit.png'];

    function turn(side, quarters) {
        return SIDES[(((SIDES.indexOf(side) + quarters) % 4) + 4) % 4];
    }

    function opposite(side) {
        return turn(side, 2);
    }

    function place(x, y, z) {
        return x + ',' + y + ',' + z;
    }

    function isGoal(design) {
        return !!(design.goal || GOAL_IMAGES.indexOf(design.image) >= 0);
    }

    function Course(doc, designs) {
        var self = this;
        this.designs = designs || doc.tile_set.designs;
        this.tiles = {};
        doc.tiles.forEach(function (t) { self.tiles[place(t.x, t.y, t.z)] = t; });
        this.placed = {};
        doc.elements.forEach(function (e) {
            var key = place(e.tile[0], e.tile[1], e.tile[2]);
            var counts = self.placed[key] = self.placed[key] || {};
            var count = e.attrs && e.attrs.count !== undefined ? e.attrs.count : 1;
            if (typeof count !== 'number' || count % 1 !== 0) count = 1;
            counts[e.type] = (counts[e.type] || 0) + Math.max(count, 1);
        });
    }

    Course.prototype.design = function (tile) { return this.designs[tile.design]; };

    Course.prototype.zone = function (key) {
        var tile = this.tiles[key];
        return !!(tile && this.design(tile).zone);
    };

    // The side a robot that came in by `enter` goes out by (null: the line does not join it).
    Course.prototype.leave = function (tile, enter) {
        var turns = tile.rotation / 90;
        var out = this.design(tile).paths[turn(enter, -turns)];
        return out === undefined ? null : turn(out, turns);
    };

    Course.prototype.beyond = function (tile, side) {
        var step = STEP[side];
        var z = tile.z + (side === tile.level_up ? 1 : side === tile.level_down ? -1 : 0);
        return place(tile.x + step[0], tile.y + step[1], z);
    };

    Course.prototype.joins = function (key, side) {
        var tile = this.tiles[key];
        if (!tile) return false;
        var design = this.design(tile);
        return !!(design.zone || isGoal(design) || this.leave(tile, side));
    };

    Course.prototype.startSide = function (tile) {
        var found = null, self = this;
        SIDES.forEach(function (enter) {
            var out = self.leave(tile, enter);
            if (out !== null && self.joins(self.beyond(tile, out), opposite(out))) found = enter;
        });
        if (found === null) {
            SIDES.forEach(function (side) {
                if (found === null && self.leave(tile, side) !== null) found = side;
            });
        }
        return found;
    };

    Course.prototype.restartSide = function (tile) {
        for (var i = 0; i < SIDES.length; i++) {
            if (this.leave(tile, SIDES[i]) !== null && this.zone(this.beyond(tile, SIDES[i]))) return SIDES[i];
        }
        return null;
    };

    Course.prototype.passage = function (n, tile, enter, out) {
        var key = place(tile.x, tile.y, tile.z);
        var counts = {}, here = this.placed[key] || {}, attrs = this.design(tile).attrs;
        Object.keys(here).forEach(function (t) { counts[t] = here[t]; });
        Object.keys(attrs).forEach(function (t) { counts[t] = (counts[t] || 0) + attrs[t]; });
        return {
            n: n,
            tile: [tile.x, tile.y, tile.z],
            enter: enter,
            exit: out,
            elements: Object.keys(counts).sort().filter(function (t) {
                return t !== CHECKPOINT && counts[t] > 0;
            }).map(function (t) { return {type: t, count: counts[t]}; }),
            checkpoint: false,
            zone: false
        };
    };

    // {end, passages} of a Line map document (see rescue/maps/line_route.py).
    function route(doc, designs) {
        var course = new Course(doc, designs);
        var passages = [], reached = {}, seen = {}, restarted = false, end = 'none';
        var at = function (spot) { return spot ? course.tiles[place(spot.x, spot.y, spot.z)] : undefined; };
        var tile = at(doc.start);
        var restart = at(doc.start2);
        var enter = tile ? course.startSide(tile) : null;
        while (tile && enter !== null) {
            var key = place(tile.x, tile.y, tile.z);
            var state = key + ':' + enter + ':' + restarted;
            if (seen[state]) { end = 'loop'; break; }
            seen[state] = true;
            var out = course.leave(tile, enter);
            var passage = course.passage(passages.length, tile, enter, out);
            passage.checkpoint = (course.placed[key] || {})[CHECKPOINT] > 0 && !reached[key];
            reached[key] = true;
            passages.push(passage);
            if (isGoal(course.design(tile))) { end = 'goal'; break; }
            var beyond = out === null ? null : course.beyond(tile, out);
            if (beyond === null || !course.tiles[beyond]) { end = 'left'; break; }
            if (course.zone(beyond)) {
                passage.zone = true;
                enter = restart && !restarted ? course.restartSide(restart) : null;
                end = 'zone';
                tile = restart;
                restarted = true;
                continue;
            }
            if (!course.joins(beyond, opposite(out))) { end = 'left'; break; }
            tile = course.tiles[beyond];
            enter = opposite(out);
        }
        return {end: end, passages: passages};
    }

    return {route: route, SIDES: SIDES, turn: turn, opposite: opposite};
});
