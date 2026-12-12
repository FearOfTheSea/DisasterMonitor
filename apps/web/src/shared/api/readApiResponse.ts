import {
  matchesApiSchema,
  type ApiSchemaName,
  type ApiSchemaTypes,
} from './generated/assistant';
import { readJsonResponse } from './http';

export async function readApiResponse<Name extends ApiSchemaName>(
  response: Response,
  schema: Name,
  invalidMessage: string,
  fallbackMessage?: string,
): Promise<ApiSchemaTypes[Name]> {
  const body = await readJsonResponse<unknown>(response, fallbackMessage);
  if (!matchesApiSchema(schema, body)) throw new Error(invalidMessage);
  return body;
}
