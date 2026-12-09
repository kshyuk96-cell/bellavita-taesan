import unittest

import invitation


class MakeDearTest(unittest.TestCase):
    def test_embedded_card_fields_without_ai_or_browser(self):
        source = 'https://makedear.com/mcard/view/Test01'
        markup = '''<html><meta property="og:title" content="테스트 결혼">
        <script>window.__NUXT__=(function(a,b,c){return {state:{main:{
        _dirtyFlags:[],editor:{
        basic:{participants:[{role:"groom",lastName:"김",firstName:a},
                             {role:"bride",lastName:"이",firstName:"민지"}],
               date:{year:2027,month:2,date:21,hour:14,minute:30},
               place:"가상웨딩",placeDetail:"1층"},
        family:{man:{father:{lastName:"김",firstName:"부친",died:b},
                     relation:{name:"아들"}},
                woman:{mother:{lastName:"이",firstName:"모친"},
                       useCustomRelation:b,customRelationName:"장녀"}},
        map:{address:"서울 테스트로 10"},
        gallery:{pictures:[{srcDisplay:c},{srcDisplay:"https://elsewhere.example/image.jpg"}]}
        }}}}}("민수",true,"https://cdn7.makedear.com/invitations/permanent/Test01/gallery-one.webp"));</script>
        </html>'''
        event = invitation.parse_page(source, markup)
        self.assertIn('makedear.com', invitation.HOSTS)
        self.assertEqual(event['when'].isoformat(), '2027-02-21T14:30:00')
        self.assertEqual((event['venue'], event['address']), ('가상웨딩 1층', '서울 테스트로 10'))
        self.assertEqual(event['families'], [('故 김부친', '아들', '김민수'), ('이모친', '장녀', '이민지')])
        self.assertEqual(event['photos'], ['https://cdn7.makedear.com/invitations/permanent/Test01/gallery-one.webp'])
