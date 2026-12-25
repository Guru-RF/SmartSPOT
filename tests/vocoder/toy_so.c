/* toy_so.c — the one exported symbol of a fixture plugin shared object. Built
 * once per variant with -DTOY_VARIANT=<toy_variant_t name>. TEST FIXTURE ONLY. */
#include "toy_plugin.h"

#ifndef TOY_VARIANT
#error "build with -DTOY_VARIANT=TOYV_..."
#endif

const smartspot_vocoder_plugin_t *smartspot_vocoder_plugin_v1(void)
{
	return toy_plugin_get(TOY_VARIANT);
}
