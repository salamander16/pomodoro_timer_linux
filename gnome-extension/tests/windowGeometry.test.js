import assert from 'node:assert/strict';
import test from 'node:test';

import {
    APPLICATION_ID,
    bottomRightFrame,
    isMainPomodoroWindow,
} from '../windowGeometry.js';

test('only the main timer window matches', () => {
    assert.equal(isMainPomodoroWindow(APPLICATION_ID, 'Pomodoro'), true);
    assert.equal(isMainPomodoroWindow(APPLICATION_ID, 'Settings'), false);
    assert.equal(isMainPomodoroWindow(APPLICATION_ID, 'Report'), false);
    assert.equal(isMainPomodoroWindow('another.app', 'Pomodoro'), false);
    assert.equal(isMainPomodoroWindow(null, null), false);
});

test('places the frame in the bottom-right of the work area', () => {
    assert.deepEqual(
        bottomRightFrame(
            {x: 0, y: 32, width: 1920, height: 1048},
            {x: 400, y: 300, width: 250, height: 160}),
        {x: 1654, y: 904, width: 250, height: 160});
});

test('supports negative monitor origins and preserves the frame size', () => {
    assert.deepEqual(
        bottomRightFrame(
            {x: -1280, y: 0, width: 1280, height: 1024},
            {x: 0, y: 0, width: 250, height: 160}),
        {x: -266, y: 848, width: 250, height: 160});
});

test('accepts a different margin and rounds logical coordinates', () => {
    assert.deepEqual(
        bottomRightFrame(
            {x: 100.4, y: 50.4, width: 1000.2, height: 800.2},
            {x: 0, y: 0, width: 250.4, height: 160.4},
            24),
        {x: 827, y: 667, width: 250, height: 160});
});
