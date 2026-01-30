/**
 * Pod21 2D Gcode Viewer
 * Lightweight canvas-based gcode preview for sliced 3D prints
 *
 * Supports: OrcaSlicer, BambuStudio, PrusaSlicer, Cura
 * Features:
 * - Layer-by-layer visualization
 * - Travel/extrusion move differentiation
 * - M82/M83 (absolute/relative) extrusion modes
 * - Layer change detection via comments and Z-height
 * - Animation playback
 *
 * Last updated: 2026-01-19
 */

(function(global) {
    'use strict';

    /**
     * Parse gcode text into layers and moves
     * @param {string} text - Raw gcode content
     * @returns {Object} { layers: Array, bounds: Object }
     */
    function parseGcode(text) {
        var lines = text.split('\n');
        var parsedLayers = [];
        var currentLayerMoves = [];
        var currentLayerZ = null;
        var pos = { x: 0, y: 0, z: 0, e: 0 };
        var minX = Infinity, maxX = -Infinity;
        var minY = Infinity, maxY = -Infinity;
        var firstExtrusionSeen = false;
        var relativeExtrusion = false; // M83 = relative, M82 = absolute

        for (var i = 0; i < lines.length; i++) {
            var line = lines[i].trim();

            // Check for layer change comments (PrusaSlicer, BambuStudio, Cura, OrcaSlicer)
            var layerComment = line.match(/;LAYER_CHANGE|;LAYER:|; layer |;Z:/i);
            if (layerComment) {
                if (currentLayerMoves.length > 0) {
                    parsedLayers.push(currentLayerMoves);
                    currentLayerMoves = [];
                }
                continue;
            }

            // Remove comments for command parsing
            var cmdLine = line.split(';')[0].trim();
            if (!cmdLine) continue;

            var parts = cmdLine.split(/\s+/);
            var cmd = parts[0].toUpperCase();

            // Detect extrusion mode
            if (cmd === 'M83') {
                relativeExtrusion = true;
                continue;
            } else if (cmd === 'M82') {
                relativeExtrusion = false;
                continue;
            }

            // Handle G92 (set position)
            if (cmd === 'G92') {
                for (var j = 1; j < parts.length; j++) {
                    var p = parts[j].toUpperCase();
                    if (p.length < 2) continue;
                    var val = parseFloat(p.substring(1));
                    if (isNaN(val)) continue;
                    if (p[0] === 'X') pos.x = val;
                    else if (p[0] === 'Y') pos.y = val;
                    else if (p[0] === 'Z') pos.z = val;
                    else if (p[0] === 'E') pos.e = val;
                }
                continue;
            }

            // Only process move commands
            if (cmd !== 'G0' && cmd !== 'G1' && cmd !== 'G00' && cmd !== 'G01') continue;

            var newPos = { x: pos.x, y: pos.y, z: pos.z, e: pos.e };
            var hasExtrusion = false;
            var eInCommand = false;

            for (var j = 1; j < parts.length; j++) {
                var p = parts[j].toUpperCase();
                if (p.length < 2) continue;
                var val = parseFloat(p.substring(1));
                if (isNaN(val)) continue;

                var axis = p[0];
                if (axis === 'X') newPos.x = val;
                else if (axis === 'Y') newPos.y = val;
                else if (axis === 'Z') newPos.z = val;
                else if (axis === 'E') {
                    eInCommand = true;
                    if (relativeExtrusion) {
                        // Relative: any positive E means extrusion
                        hasExtrusion = val > 0;
                        newPos.e = pos.e + val;
                    } else {
                        // Absolute: E must be greater than previous
                        hasExtrusion = val > pos.e;
                        newPos.e = val;
                    }
                }
            }

            // G0 is always travel (no extrusion), even if E is present
            if (cmd === 'G0' || cmd === 'G00') {
                hasExtrusion = false;
            }

            // Detect layer change by Z increase
            if (currentLayerZ === null) {
                currentLayerZ = newPos.z;
            } else if (newPos.z > currentLayerZ + 0.04) {
                if (currentLayerMoves.length > 0) {
                    parsedLayers.push(currentLayerMoves);
                    currentLayerMoves = [];
                }
                currentLayerZ = newPos.z;
            }

            // Add move if XY position changed
            var dx = newPos.x - pos.x;
            var dy = newPos.y - pos.y;
            if (Math.abs(dx) > 0.001 || Math.abs(dy) > 0.001) {
                // For first extrusion, don't draw line from origin
                if (hasExtrusion && !firstExtrusionSeen) {
                    firstExtrusionSeen = true;
                    // Start fresh - just move to position
                    pos.x = newPos.x;
                    pos.y = newPos.y;
                } else {
                    currentLayerMoves.push({
                        x1: pos.x, y1: pos.y,
                        x2: newPos.x, y2: newPos.y,
                        ext: hasExtrusion
                    });

                    if (hasExtrusion) {
                        minX = Math.min(minX, pos.x, newPos.x);
                        maxX = Math.max(maxX, pos.x, newPos.x);
                        minY = Math.min(minY, pos.y, newPos.y);
                        maxY = Math.max(maxY, pos.y, newPos.y);
                    }
                }
            }

            // Update position
            pos.x = newPos.x;
            pos.y = newPos.y;
            pos.z = newPos.z;
            pos.e = newPos.e;
        }

        if (currentLayerMoves.length > 0) parsedLayers.push(currentLayerMoves);

        console.log('[GcodeViewer] Parsed', parsedLayers.length, 'layers, max Z:', currentLayerZ, 'mm');
        return { layers: parsedLayers, bounds: { minX: minX, maxX: maxX, minY: minY, maxY: maxY } };
    }

    /**
     * Render layers to canvas
     * @param {CanvasRenderingContext2D} ctx - Canvas context
     * @param {number} canvasWidth - Canvas width in CSS pixels
     * @param {number} canvasHeight - Canvas height in CSS pixels
     * @param {Array} layers - Parsed layers
     * @param {Object} bounds - Model bounds
     * @param {number} currentLayer - Current layer index to render up to
     * @param {boolean} showTravel - Whether to show travel moves
     */
    function render(ctx, canvasWidth, canvasHeight, layers, bounds, currentLayer, showTravel) {
        var w = canvasWidth, h = canvasHeight, pad = 30;
        ctx.fillStyle = '#1a1a1a';
        ctx.fillRect(0, 0, w, h);

        if (layers.length === 0) {
            ctx.fillStyle = '#666';
            ctx.font = '16px sans-serif';
            ctx.textAlign = 'center';
            ctx.fillText('No geometry found', w / 2, h / 2);
            return;
        }

        var modelW = Math.max(bounds.maxX - bounds.minX, 1);
        var modelH = Math.max(bounds.maxY - bounds.minY, 1);
        var scale = Math.min((w - pad * 2) / modelW, (h - pad * 2) / modelH);
        var offsetX = (w - modelW * scale) / 2;
        var offsetY = (h - modelH * scale) / 2;

        function tx(px) { return (px - bounds.minX) * scale + offsetX; }
        function ty(py) { return h - ((py - bounds.minY) * scale + offsetY); }

        // Draw grid
        ctx.strokeStyle = '#2a2a2a';
        ctx.lineWidth = 1;
        for (var gx = Math.floor(bounds.minX / 10) * 10; gx <= bounds.maxX; gx += 10) {
            ctx.beginPath();
            ctx.moveTo(tx(gx), ty(bounds.minY));
            ctx.lineTo(tx(gx), ty(bounds.maxY));
            ctx.stroke();
        }
        for (var gy = Math.floor(bounds.minY / 10) * 10; gy <= bounds.maxY; gy += 10) {
            ctx.beginPath();
            ctx.moveTo(tx(bounds.minX), ty(gy));
            ctx.lineTo(tx(bounds.maxX), ty(gy));
            ctx.stroke();
        }

        // Draw moves
        var endLayer = Math.min(currentLayer + 1, layers.length);
        for (var li = 0; li < endLayer; li++) {
            var layer = layers[li], isTop = (li === endLayer - 1);
            for (var mi = 0; mi < layer.length; mi++) {
                var m = layer[mi];
                if (!m.ext && !showTravel) continue;
                ctx.beginPath();
                ctx.moveTo(tx(m.x1), ty(m.y1));
                ctx.lineTo(tx(m.x2), ty(m.y2));
                ctx.strokeStyle = m.ext ? (isTop ? '#ff931c' : '#804000') : '#444';
                ctx.lineWidth = m.ext ? (isTop ? 2 : 1) : 0.5;
                ctx.stroke();
            }
        }

        // Draw dimensions
        ctx.fillStyle = '#666';
        ctx.font = '12px monospace';
        ctx.textAlign = 'left';
        ctx.fillText(modelW.toFixed(1) + ' x ' + modelH.toFixed(1) + ' mm', 10, h - 10);
    }

    // Export
    global.GcodeViewer2D = {
        parseGcode: parseGcode,
        render: render
    };

})(typeof window !== 'undefined' ? window : this);
