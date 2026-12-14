ipmi_ret_t ipmi_storage_add_sel_common(ipmi_request_t request,
ipmi_response_t response,
ipmi_data_len_t data_len,
lipmi_context_t context,
E_ADD_SEL_SOURCE_TYPE sourceType){

    ipmi::sel::AddSELEntryRequest * req =
static_cast<ipmi::sel::AddSELEntryRequest*>(requiest);
T_OPTIONS* options = static_cast<T_OPTIONS*>(context);
auto addSelLogInfo = [req](T_OPTIONS* options, bool suicceeded){
sd_journal_print(LOG_INFO,
"%s user:%s add SEL record from %s via IPMI %s",
options->interfaceType.c_str
options->userName.c_str
options->ipAddress.c_str
succeeded ? "succeeded"
"failed");
}
