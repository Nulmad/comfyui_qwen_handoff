// Shows the positive / negative prompts produced by
// "Qwen — Split Positive / Negative" in two read-only boxes on the node.
import { app } from "../../scripts/app.js";
import { ComfyWidgets } from "../../scripts/widgets.js";

const NODE_TYPE = "QwenSplitPositiveNegative";

function setPreview(node, name, value) {
    let widget = node.widgets?.find((w) => w.name === name);
    if (!widget) {
        widget = ComfyWidgets["STRING"](
            node, name, ["STRING", { multiline: true }], app
        ).widget;
        // Display only: never sent to the backend or treated as a setting.
        widget.options = { ...(widget.options || {}), serialize: false };
        if (widget.inputEl) {
            widget.inputEl.readOnly = true;
            widget.inputEl.style.opacity = "0.85";
            widget.inputEl.placeholder = name.replace("_", " ");
        }
    }
    widget.value = value ?? "";
    if (widget.inputEl) widget.inputEl.value = widget.value;
}

app.registerExtension({
    name: "QwenGPUHandoff.SplitPreview",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_TYPE) return;

        // Create the two boxes as soon as the node is added, empty until a run.
        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = onNodeCreated?.apply(this, arguments);
            setPreview(this, "generated_positive", "");
            setPreview(this, "generated_negative", "");
            this.setSize([Math.max(this.size[0], 360), this.computeSize()[1]]);
            return r;
        };

        // Fill them with what the node produced.
        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            setPreview(this, "generated_positive", message?.positive_text?.[0]);
            setPreview(this, "generated_negative", message?.negative_text?.[0]);
            app.graph.setDirtyCanvas(true, true);
        };
    },
});
