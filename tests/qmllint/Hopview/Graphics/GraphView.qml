import QtQuick

Item {
    property var samples: []
    property bool profile: false
    property bool diagnostic: false
    property bool service: false
    property double startMs: 0
    property double spanMs: 1
    property int pixels: 1
    property real baselineP95: -1
    property real ceiling: 100
    property real rowHeight: 30
    property real maxGap: 2
    property color accent: "#58d5af"
}
