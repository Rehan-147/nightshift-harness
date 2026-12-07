import { findProject } from "../../../../lib/db";
import { json } from "../../../../lib/http";

// Next.js 15 route handler: GET /api/projects/:id
export async function GET(_req: Request, context: { params: Promise<{ id: string }> }) {
  // @ts-expect-error -- kept from the Next 14 version of this file
  const { id } = context.params;
  const project = await findProject(id);
  if (!project) {
    console.error(`Project ${id} not found`);
    return json({ error: "not_found" }, 404);
  }
  return json(project);
}
