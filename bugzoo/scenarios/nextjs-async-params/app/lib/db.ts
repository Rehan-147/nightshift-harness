// In-memory stand-in for the Supabase client used by the real app.
export interface Project {
  id: string;
  name: string;
  ownerId: string;
}

const PROJECTS: Project[] = [
  { id: "p_101", name: "Landing page", ownerId: "u_1" },
  { id: "p_102", name: "Pricing experiment", ownerId: "u_1" },
];

export async function findProject(id: string): Promise<Project | null> {
  return PROJECTS.find((p) => p.id === id) ?? null;
}
