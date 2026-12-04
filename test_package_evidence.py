import unittest
from package_evidence import parse_lock
from build_inventory import build_inventory
from normalize_agentprov import normalize_context
from export_cyclonedx import make_component

class PackageEvidenceTests(unittest.TestCase):
    def test_npm_scoped_and_transitive_are_lockfile_claims(self):
        text='{"lockfileVersion":3,"packages":{"":{"version":"1"},"node_modules/@scope/a":{"version":"2.1.0"},"node_modules/a/node_modules/b":{"version":"3.0.0"}}}'
        result=parse_lock('package-lock.json',text,'final','/testbed/package-lock.json')
        self.assertEqual({(x['name'],x['version']) for x in result},{('@scope/a','2.1.0'),('b','3.0.0')})
        self.assertTrue(all(x['state']=='present_in_final_lockfile' for x in result))

    def test_multiple_ecosystems_and_initial_state(self):
        for name,text,ecosystem in [('Cargo.lock','[[package]]\nname="serde"\nversion="1.0.0"','Cargo'),('Gemfile.lock','GEM\n  specs:\n    rake (13.2.1)\n','RubyGems'),('go.sum','golang.org/x/text v0.3.0 h1:hash\n','Go')]:
            result=parse_lock(name,text,'initial',name)
            self.assertEqual(result[0]['ecosystem'],ecosystem)
            self.assertEqual(result[0]['state'],'present_in_initial_lockfile')

    def test_scoped_npm_survives_normalization_inventory_and_export(self):
        row=parse_lock('package-lock.json','{"packages":{"node_modules/@scope/a":{"version":"1.2.3"}}}', 'initial','package-lock.json')[0]
        context={'run_id':'r','runtime_events':[{'id':'1','event_type':'transcript_observation','source':'setupbench_evidence','payload':{'payload':{'raw':row}}}]}
        inventory=build_inventory(normalize_context(context))
        resource=next(x for x in inventory['resources'] if x['resource_id']=='package:npm/@scope/a@1.2.3')
        self.assertEqual(resource['lifecycle'][0]['state'],'present_in_initial_lockfile')
        self.assertEqual(str(make_component(resource).purl),'pkg:npm/%40scope/a@1.2.3')

if __name__=='__main__': unittest.main()
