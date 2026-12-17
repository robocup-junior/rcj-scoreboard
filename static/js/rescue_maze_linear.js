/*
 * Linear wall / reachable tile detection for the Maze map editors.
 *
 * Taken from the Rescue CMS (https://github.com/robocup-junior/rcj-rescue-cms,
 * public/javascripts/admin/mapEditor/mazeLinear.js, commit b36fd4ad55fa148734f1c5bb7ad2c79ca8cad66c)
 * under its MIT licence:
 *
 *   The MIT License (MIT)
 *
 *   Copyright (c) 2016 Fredrik Lofgren
 *
 *   Permission is hereby granted, free of charge, to any person obtaining a copy of this software
 *   and associated documentation files (the "Software"), to deal in the Software without
 *   restriction, including without limitation the rights to use, copy, modify, merge, publish,
 *   distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
 *   Software is furnished to do so, subject to the following conditions:
 *
 *   The above copyright notice and this permission notice shall be included in all copies or
 *   substantial portions of the Software.
 *
 *   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
 *   BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
 *   NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
 *   DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 *   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
 *
 * Changed from the CMS file: one loop visits the cells in coordinate order (z, y, x) instead of the
 * order they were stored in, so the result does not depend on it; the start tile counts as walled
 * unless $scope.startWalled is false (the `virtual_wall` flag of the start type, like the server);
 * `tile.black` stands for any tile whose element type has that flag, and `tile.start` for any tile whose
 * element type has the role start (the first one, in coordinate order, is the start tile: the map has
 * no `startTile` field). rescue/maps/maze_linear.py is the
 * server's port of the same algorithm; rescue/tests/fixtures/maze_linear.json holds results of the
 * CMS file itself, which both ports must give.
 * Browser: window.MazeLinear. Node: require.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.MazeLinear = factory();
})(this, function () {
    function byZYX(a, b) {
        var p = a.split(',').map(Number), q = b.split(',').map(Number);
        return p[2] - q[2] || p[1] - q[1] || p[0] - q[0];
    }

    // The start tile: the first tile cell (z, y, x) flagged `start`, as {x, y, z}; null when none is.
    function findStart(cells) {
        var key = Object.keys(cells).sort(byZYX).find(function (index) {
            return cells[index].tile && cells[index].tile.start;
        });
        if (key === undefined) return null;
        var p = key.split(',').map(Number);
        return { x: p[0], y: p[1], z: p[2] };
    }

    /**
     * Recalculates isLinear, virtualWall, ignoreWall and tile.reachable for every cell.
     * @param $scope object with cells (keyed "x,y,z"), startWalled, width, length and height; cells is updated in place
     */
    function recalculate($scope) {
        function recalculateLinear() {
            //console.log($scope.cells)
            $scope.virtualWall = [];
            //console.log($scope.cells);
            var startTile = findStart($scope.cells);
            if (startTile === null)
                return;

            // Reset all previous linear walls
            for (var index in $scope.cells) {
                $scope.cells[index].isLinear = false;
                $scope.cells[index].virtualWall = false;
                $scope.cells[index].ignoreWall = false;
                $scope.cells[index].changeFloorWall = undefined;
                if ($scope.cells[index].tile) {
                    $scope.cells[index].tile.reachable = false;
                }
            }

            let startTilePosition = startTile.x + "," + startTile.y + "," + startTile.z;
            for (var index of Object.keys($scope.cells).sort(byZYX)) {
                if ($scope.cells[index].tile) {
                    let tile = $scope.cells[index].tile;
                    var x = Number(index.split(',')[0]);
                    var y = Number(index.split(',')[1]);
                    var z = Number(index.split(',')[2]);
                    // Set to virtual wall around the black tile and start tile
                    if (tile.black || (index == startTilePosition && $scope.startWalled !== false)) {
                        setVirtualWall(x, y - 1, z);
                        setVirtualWall(x + 1, y, z);
                        setVirtualWall(x - 1, y, z);
                        setVirtualWall(x, y + 1, z);
                    }

                    // Remove wall from elevator
                    if (tile.changeFloorTo != undefined && tile.changeFloorTo != z) {
                        setIgnoreWall(x, y - 1, z, tile.changeFloorTo);
                        setIgnoreWall(x + 1, y, z, tile.changeFloorTo);
                        setIgnoreWall(x - 1, y, z, tile.changeFloorTo);
                        setIgnoreWall(x, y + 1, z, tile.changeFloorTo);
                    }
                }
            }

            // Start it will all 4 + 8 walls around the starting tile
            recurs(startTile.x - 1, startTile.y, startTile.z);
            recurs(startTile.x + 1, startTile.y, startTile.z);
            recurs(startTile.x, startTile.y - 1, startTile.z);
            recurs(startTile.x, startTile.y + 1, startTile.z);

            //Top Left
            recurs(startTile.x - 1, startTile.y - 2, startTile.z);
            recurs(startTile.x - 2, startTile.y - 1, startTile.z);

            //Top Right
            recurs(startTile.x + 1, startTile.y - 2, startTile.z);
            recurs(startTile.x + 2, startTile.y - 1, startTile.z);

            //Bottom Left
            recurs(startTile.x - 1, startTile.y + 2, startTile.z);
            recurs(startTile.x - 2, startTile.y + 1, startTile.z);

            //Bottom Right
            recurs(startTile.x + 1, startTile.y + 2, startTile.z);
            recurs(startTile.x + 2, startTile.y + 1, startTile.z);

            reachable(startTile.x, startTile.y, startTile.z);
        }

        function isOdd(num) {
            return num % 2;
        }

        function reachable(x, y, z) {
            if (x > $scope.width * 2 + 1 || x < 0 ||
                y > $scope.length * 2 + 1 || y < 0 ||
                z > $scope.height || z < 0)
                return;

            if ($scope.cells[pos(x, y, z)] != undefined && $scope.cells[pos(x, y, z)].tile && $scope.cells[pos(x, y, z)].tile.reachable) return;
            setReachable(x, y, z);

            // Top
            if (!wallExist(x, y - 1, z)) {
                reachable(x, y - 2, z);
            }
            // Right
            if (!wallExist(x + 1, y, z)) {
                reachable(x + 2, y, z);
            }
            // Left
            if (!wallExist(x - 1, y, z)) {
                reachable(x - 2, y, z);
            }
            // Bottom
            if (!wallExist(x, y + 1, z)) {
                reachable(x, y + 2, z);
            }

            // Elevator
            if ($scope.cells[pos(x, y, z)].tile.changeFloorTo != undefined && $scope.cells[pos(x, y, z)].tile.changeFloorTo != z) {
                reachable(x, y, $scope.cells[pos(x, y, z)].tile.changeFloorTo);
            }
        }

        function pos(x, y, z) {
            return `${x},${y},${z}`;
        }

        function wallExist(x, y, z) {
            let cell = $scope.cells[pos(x, y, z)];
            if (!cell) return false;
            return cell.isWall == true;
        }

        function setReachable(x, y, z) {
            if ($scope.cells[pos(x, y, z)]) {
                $scope.cells[pos(x, y, z)].tile.reachable = true;
            } else {
                $scope.cells[pos(x, y, z)] = {
                    isTile: true,
                    isLinear: false,
                    tile: {
                        reachable: true
                    }
                };
            }
        }

        function setIgnoreWall(x, y, z, nextLvl) {
            if ($scope.cells[pos(x, y, z)]) {
                $scope.cells[pos(x, y, z)].ignoreWall = !(wallExist(x, y, z) && wallExist(x, y, nextLvl));
                $scope.cells[pos(x, y, z)].changeFloorWall = nextLvl;
            } else {
                $scope.cells[pos(x, y, z)] = {
                    ignoreWall: !(wallExist(x, y, z) && wallExist(x, y, nextLvl)),
                    changeFloorWall: nextLvl
                };
            }
        }

        function setVirtualWall(x, y, z) {
            if ($scope.cells[pos(x, y, z)]) {
                $scope.cells[pos(x, y, z)].virtualWall = true;
            } else {
                $scope.cells[pos(x, y, z)] = {
                    virtualWall: true
                };
            }
        }

        function recurs(x, y, z) {
            if (x < 0 || y < 0 || z < 0) {
                return;
            }

            var cell = $scope.cells[x + ',' + y + ',' + z];




            // If this is a wall that doesn't exists
            if (!cell)
                return;
            // Outside of the current maze size.
            if (x > $scope.width * 2 + 1 || x < 0 ||
                y > $scope.length * 2 + 1 || y < 0 ||
                z > $scope.height || z < 0)
                return;

            // Already visited this, returning
            if (cell.isLinear)
                return;
            if ((cell.isWall || cell.virtualWall) && cell.ignoreWall != true) {
                cell.isLinear = true;

                // horizontal walls
                if (isOdd(x) && !isOdd(y)) {
                    // Set tiles around this wall to linear
                    setTileLinear(x - 2, y - 1, z);
                    setTileLinear(x, y - 1, z);
                    setTileLinear(x + 2, y - 1, z);
                    setTileLinear(x - 2, y + 1, z);
                    setTileLinear(x, y + 1, z);
                    setTileLinear(x + 2, y + 1, z);
                    // Check neighbours
                    recurs(x + 2, y, z);
                    recurs(x - 2, y, z);
                    recurs(x - 1, y - 1, z);
                    recurs(x - 1, y + 1, z);
                    recurs(x + 1, y - 1, z);
                    recurs(x + 1, y + 1, z);
                } // Vertical wall
                else if (!isOdd(x) && isOdd(y)) {
                    // Set tiles around this wall to linear
                    setTileLinear(x - 1, y - 2, z);
                    setTileLinear(x - 1, y, z);
                    setTileLinear(x - 1, y + 2, z);
                    setTileLinear(x + 1, y - 2, z);
                    setTileLinear(x + 1, y, z);
                    setTileLinear(x + 1, y + 2, z);
                    // Check neighbours
                    recurs(x, y - 2, z);
                    recurs(x, y + 2, z);
                    recurs(x - 1, y - 1, z);
                    recurs(x - 1, y + 1, z);
                    recurs(x + 1, y - 1, z);
                    recurs(x + 1, y + 1, z);
                }
            }

            if (cell.isWall && cell.ignoreWall != true && cell.changeFloorWall != undefined) {
                cell.isLinear = true;

                // horizontal walls
                if (isOdd(x) && !isOdd(y)) {
                    // Set tiles around this wall to linear
                    setTileLinear(x - 2, y - 1, cell.changeFloorWall);
                    setTileLinear(x, y - 1, cell.changeFloorWall);
                    setTileLinear(x + 2, y - 1, cell.changeFloorWall);
                    setTileLinear(x - 2, y + 1, cell.changeFloorWall);
                    setTileLinear(x, y + 1, cell.changeFloorWall);
                    setTileLinear(x + 2, y + 1, cell.changeFloorWall);
                    // Check neighbours
                    recurs(x + 2, y, cell.changeFloorWall);
                    recurs(x - 2, y, cell.changeFloorWall);
                    recurs(x - 1, y - 1, cell.changeFloorWall);
                    recurs(x - 1, y + 1, cell.changeFloorWall);
                    recurs(x + 1, y - 1, cell.changeFloorWall);
                    recurs(x + 1, y + 1, cell.changeFloorWall);
                } // Vertical wall
                else if (!isOdd(x) && isOdd(y)) {
                    // Set tiles around this wall to linear
                    setTileLinear(x - 1, y - 2, cell.changeFloorWall);
                    setTileLinear(x - 1, y, cell.changeFloorWall);
                    setTileLinear(x - 1, y + 2, cell.changeFloorWall);
                    setTileLinear(x + 1, y - 2, cell.changeFloorWall);
                    setTileLinear(x + 1, y, cell.changeFloorWall);
                    setTileLinear(x + 1, y + 2, cell.changeFloorWall);
                    // Check neighbours
                    recurs(x, y - 2, cell.changeFloorWall);
                    recurs(x, y + 2, cell.changeFloorWall);
                    recurs(x - 1, y - 1, cell.changeFloorWall);
                    recurs(x - 1, y + 1, cell.changeFloorWall);
                    recurs(x + 1, y - 1, cell.changeFloorWall);
                    recurs(x + 1, y + 1, cell.changeFloorWall);
                }
            }
        }

        function setTileLinear(x, y, z) {
            if (x < 0 || y < 0 || z < 0) {
                return;
            }

            // Check that this is an actual tile, not a wall
            var cell = $scope.cells[x + ',' + y + ',' + z];
            if (cell) {
                cell.isLinear = true;
            } else {
                $scope.cells[x + ',' + y + ',' + z] = {
                    isTile: true,
                    isLinear: true,
                    tile: {
                        changeFloorTo: z
                    }
                };
            }
        }

        recalculateLinear();
    }

    return { recalculate: recalculate };
});
