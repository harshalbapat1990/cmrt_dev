import http from "@/http";

export type OrganisationAdminContact = {
  display_name: string;
  email: string;
};

export type OrganisationAdminContacts = {
  available: boolean;
  admins: OrganisationAdminContact[];
};

class OrganisationAdminContactsService {
  async fetchMyOrganisationAdmins(): Promise<OrganisationAdminContacts> {
    const response = await http.get<OrganisationAdminContacts>(
      "/api/me/organisation-admins",
    );
    return response.data;
  }
}

export default new OrganisationAdminContactsService();
