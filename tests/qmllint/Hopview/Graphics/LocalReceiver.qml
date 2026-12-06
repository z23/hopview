import QtQml

QtObject {
    property string database: ""
    readonly property bool running: false
    readonly property bool busy: false
    readonly property string message: ""
    function start(address) {}
    function stop() {}
}
