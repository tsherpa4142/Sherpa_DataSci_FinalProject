import reportUrl from "../../../docs/PROJECT_REPORT.pdf?url";
import "./documentation.css";

export default function DocumentationPage({ onClose }: { onClose: () => void }) {
  return (
    <article className="docs-page docs-article" style={{ maxWidth: "42rem", margin: "0 auto", padding: "2rem 1.5rem 4rem" }}>
      <button type="button" className="button primary" onClick={onClose} style={{ marginBottom: "1.5rem" }}>
        Back to map
      </button>
      <h1>Ann Arbor building footprints</h1>
      <p>
        The city scan traced roof outlines from aerial imagery. The project report compares
        those outlines with Microsoft’s building footprints and shows where the two inventories
        disagree most often.
      </p>
      <p><a href={reportUrl}>Read the project report (PDF)</a></p>
      <h2>Review an outline</h2>
      <p>
        Open Layers to compare the project and Microsoft outlines. Select a footprint to inspect
        it against the imagery. In Review, keep or reject a pending outline. Under Edit footprints,
        merge pieces of one roof or split an outline that covers two buildings.
      </p>
      <h2>Read the export</h2>
      <p>
        Database exports footprints with confirmed status. The city scanner assigns this status
        when it saves a roof. Review Activity shows recorded decisions and later edits. A
        completed scan cell tells you that the scanner visited the area.
      </p>
    </article>
  );
}
