export const APPLICATION_ID = 'io.github.salamander16.PomodoroTimer';
export const MAIN_WINDOW_TITLE = 'Pomodoro';
export const WINDOW_MARGIN = 16;

export function isMainPomodoroWindow(applicationId, title) {
    return applicationId === APPLICATION_ID && title === MAIN_WINDOW_TITLE;
}

export function bottomRightFrame(workArea, frame, margin = WINDOW_MARGIN) {
    const width = Math.round(frame.width);
    const height = Math.round(frame.height);

    return {
        x: Math.round(workArea.x + workArea.width - width - margin),
        y: Math.round(workArea.y + workArea.height - height - margin),
        width,
        height,
    };
}
