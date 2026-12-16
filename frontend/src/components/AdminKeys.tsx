import { useSearchParams } from "react-router-dom";
import BulkKeyEditor from "./BulkKeyEditor";
import { PageHeader } from "./Page";

export default function AdminKeys({
  saveApiKeysInDb = false,
  enterpriseEnabled = false,
}: {
  saveApiKeysInDb?: boolean;
  enterpriseEnabled?: boolean;
}) {
  const [params] = useSearchParams();
  return (
    <section className="flex w-full flex-col gap-6">
      <PageHeader
        title="Key policies"
        description={
          <>
            Search the entire installation, select individual results or every
            matching key, and apply one policy change safely. Each person has
            one working key: to switch someone to a blocked key, block their
            current key, then unblock the other.{" "}
            {saveApiKeysInDb
              ? "Stored key secrets can be revealed by administrators."
              : "This page never reveals key secrets."}
          </>
        }
      />
      <BulkKeyEditor
        expanded
        initialBlocked={params.get("blocked") === "true"}
        saveApiKeysInDb={saveApiKeysInDb}
        enterpriseEnabled={enterpriseEnabled}
      />
    </section>
  );
}
